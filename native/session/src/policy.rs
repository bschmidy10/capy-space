use super::*;
use std::sync::{Mutex, atomic::{AtomicU64, Ordering}};
use std::time::{Duration, Instant};

/// Local timer and manual-lock fence layered on the OS grant. Construct one
/// per hub, after applying Availability::protection_required to its settings.
/// A new hub in timed mode starts locked; session mode can reuse a live broker.
pub struct HelloLock {
    session: Session,
    duration: Option<Duration>,
    deadline: Mutex<Option<(GrantId, Instant)>>,
    revision: AtomicU64,
    verifying: Mutex<()>,
    // A local lock stays closed even if fencing Windows objects failed.
    manually_locked: std::sync::atomic::AtomicBool,
}
impl HelloLock {
    pub fn new(session: Session, duration: Option<Duration>) -> Self {
        Self { session, duration: duration.filter(|d| !d.is_zero()), deadline: Mutex::new(None),
            revision: AtomicU64::new(0), verifying: Mutex::new(()), manually_locked: false.into() }
    }
    fn permits(&self, id: GrantId) -> bool {
        !self.manually_locked.load(Ordering::SeqCst) && (self.duration.is_none() ||
            self.deadline.lock().ok().is_some_and(|d| d.is_some_and(|(grant, until)| grant == id && Instant::now() < until)))
    }
    pub fn current_grant(&self) -> Option<GrantId> {
        let id = self.session.current_grant()?;
        self.permits(id).then_some(id)
    }
    pub fn minutes_left(&self, id: &GrantId) -> Option<u64> {
        let deadline = self.deadline.lock().ok()?;
        let (grant, until) = deadline.as_ref()?;
        if grant != id { return None; }
        Some((until.saturating_duration_since(Instant::now()).as_secs_f64() / 60.0).round_ties_even() as u64)
    }
    pub fn locked(&self) -> bool { self.current_grant().is_none() }
    pub fn validate_grant(&self, id: &GrantId) -> bool { self.session.validate_grant(id) && self.permits(*id) }
    pub fn revoke(&self) -> Result<()> {
        // Serialize final publication with local fencing. The raw request
        // rechecks this revision inside its named reservation mutex.
        let mut deadline = self.deadline.lock().map_err(|_| denied())?;
        self.revision.fetch_add(1, Ordering::SeqCst);
        self.manually_locked.store(true, Ordering::SeqCst);
        *deadline = None;
        drop(deadline);
        self.session.revoke()
    }
    pub fn verify_user_initiated(&self) -> Result<GrantId> {
        let _single = self.verifying.try_lock().map_err(|_| why("DeviceBusy"))?;
        let revision = self.revision.load(Ordering::SeqCst);
        if let Some(id) = self.current_grant() {
            return if self.revision.load(Ordering::SeqCst) == revision { Ok(id) } else { Err(denied()) };
        }
        // A transient busy probe within a valid timed interval must retry the
        // existing broker. Only an expired timer or an explicit lock requires
        // replacing an active reservation with a fresh verification.
        let expired = self.duration.is_some() && self.deadline.lock().map_err(|_| denied())?
            .is_none_or(|(_, until)| Instant::now() >= until);
        let fresh = expired || self.manually_locked.load(Ordering::SeqCst);
        let same = || self.revision.load(Ordering::SeqCst) == revision;
        let id = self.session.request(fresh, same)?;
        let mut deadline = self.deadline.lock().map_err(|_| denied())?;
        if !same() || !self.session.validate_grant(&id) { return Err(denied()); }
        *deadline = match self.duration {
            Some(d) => Some((id, Instant::now().checked_add(d).ok_or_else(denied)?)),
            None => None,
        };
        self.manually_locked.store(false, Ordering::SeqCst);
        Ok(id)
    }
    pub fn confirm_user_initiated(&self, id: &GrantId) -> Result<()> {
        if !self.validate_grant(id) { return Err(denied()); }
        self.session.confirm_user_initiated(id)?;
        if self.validate_grant(id) { Ok(()) } else { Err(denied()) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::{Fake, Fixture};

    #[test]
    fn busy_probe_within_timed_interval_reuses_same_broker_without_another_prompt() {
        let f = Fixture::new();
        let fake = Fake::healthy();
        let skip = fake.skip_one_probe.clone();
        let t = f.start(fake);
        f.published();
        let lock = HelloLock::new(f.session.clone(), Some(Duration::from_secs(60)));
        *lock.deadline.lock().unwrap() = Some((f.id, Instant::now() + Duration::from_secs(60)));
        skip.store(true, Ordering::SeqCst);
        assert_eq!(lock.verify_user_initiated().unwrap(), f.id);
        assert!(lock.validate_grant(&f.id));
        lock.revoke().unwrap();
        assert!(t.join().unwrap().is_err());
    }

    #[test]
    fn timer_is_bound_to_original_live_grant_and_starts_closed_after_restart() {
        let f = Fixture::new();
        let t = f.start(Fake::healthy());
        f.published();
        let duration = Some(Duration::from_secs(60));
        let lock = HelloLock::new(f.session.clone(), duration);
        assert!(lock.locked());
        assert!(HelloLock::new(f.session.clone(), None).validate_grant(&f.id));
        *lock.deadline.lock().unwrap() = Some((f.id, Instant::now() + Duration::from_secs(60)));
        assert_eq!(lock.current_grant(), Some(f.id));
        assert!(HelloLock::new(f.session.clone(), duration).locked());
        *lock.deadline.lock().unwrap() = Some((random().unwrap(), Instant::now() + Duration::from_secs(60)));
        assert!(lock.locked());
        *lock.deadline.lock().unwrap() = Some((f.id, Instant::now()));
        assert!(!lock.validate_grant(&f.id));
        lock.revoke().unwrap();
        assert!(lock.current_grant().is_none());
        assert!(t.join().unwrap().is_err());
    }
}
