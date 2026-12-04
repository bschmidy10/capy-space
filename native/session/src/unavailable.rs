//! Platforms without a Windows logon session cannot issue or validate a Hello grant.
use crate::{Availability, GrantId};
use std::{io, path::Path, time::Duration};

fn unsupported() -> io::Error {
    io::Error::new(io::ErrorKind::Unsupported, "Windows Hello requires Windows")
}

pub fn availability() -> io::Result<Availability> {
    Err(unsupported())
}

/// Exit with the broker protocol's generic failure code, before reading stdin.
#[doc(hidden)]
pub fn broker_main() -> i32 {
    1
}

#[derive(Clone)]
pub struct Session {
    _private: (),
}

impl Session {
    pub fn for_installation(_root: &Path, _installation_token: &[u8]) -> io::Result<Self> {
        Err(unsupported())
    }

    pub fn locked(&self) -> bool {
        true
    }

    pub fn current_grant(&self) -> Option<GrantId> {
        None
    }

    pub fn validate_grant(&self, _expected: &GrantId) -> bool {
        false
    }

    pub fn revoke(&self) -> io::Result<()> {
        Err(unsupported())
    }

    pub fn verify_user_initiated(&self) -> io::Result<GrantId> {
        Err(unsupported())
    }

    pub fn confirm_user_initiated(&self, _expected: &GrantId) -> io::Result<()> {
        Err(unsupported())
    }
}

pub struct HelloLock {
    session: Session,
}

impl HelloLock {
    pub fn new(session: Session, _duration: Option<Duration>) -> Self {
        Self { session }
    }

    pub fn locked(&self) -> bool {
        self.session.locked()
    }

    pub fn current_grant(&self) -> Option<GrantId> {
        self.session.current_grant()
    }

    pub fn validate_grant(&self, expected: &GrantId) -> bool {
        self.session.validate_grant(expected)
    }

    pub fn revoke(&self) -> io::Result<()> {
        self.session.revoke()
    }

    pub fn verify_user_initiated(&self) -> io::Result<GrantId> {
        self.session.verify_user_initiated()
    }

    pub fn confirm_user_initiated(&self, expected: &GrantId) -> io::Result<()> {
        self.session.confirm_user_initiated(expected)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn assert_unsupported<T>(result: io::Result<T>) {
        assert_eq!(result.err().expect("must refuse OS authentication").kind(), io::ErrorKind::Unsupported);
    }

    #[test]
    fn unsupported_backend_refuses_authentication_in_both_lock_modes() {
        assert_unsupported(availability());
        assert_unsupported(Session::for_installation(Path::new("synthetic"), b"synthetic-install-token"));
        assert_ne!(broker_main(), 0);

        // The production constructor already refused. Exercise every subsequent
        // gate as well, with an internal instance and a synthetic grant ID.
        for duration in [None, Some(Duration::from_secs(60))] {
            let lock = HelloLock::new(Session { _private: () }, duration);
            let id = [0x42; 16];
            assert!(lock.locked());
            assert_eq!(lock.current_grant(), None);
            assert!(!lock.validate_grant(&id));
            assert_unsupported(lock.verify_user_initiated());
            assert_unsupported(lock.confirm_user_initiated(&id));
            assert_unsupported(lock.revoke());
            assert!(lock.locked());
        }
    }
}
