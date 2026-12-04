//! Inputs come from one consistent SQLite snapshot. Use the existing secure writer to apply deletions.
use crate::Kind;

pub const MAX_UNPINNED: usize = 1000;
pub const MAX_UNPINNED_BYTES: u64 = 64 * 1024 * 1024;

/// Mirrors clips.cost. Supply the actual stored lookup (NFKC/casefold), and the stored title.
pub fn row_cost(kind: Kind, text: &str, lookup: &str, app: Option<&str>, title: Option<&str>) -> u64 {
    text.len() as u64 + lookup.len() as u64 + app.unwrap_or("").len() as u64
        + title.unwrap_or("").len() as u64 + if kind == Kind::Text { 3152 } else { 80 }
}

#[derive(Clone, Copy, Debug)]
pub struct Row {
    pub id: i64,
    pub ts: f64,
    pub pinned: bool,
    pub legacy: bool,
    pub cost: u64,
    /// Length of the protected DB blob, including its encryption overhead.
    pub protected_bytes: u64,
}

#[derive(Debug, PartialEq, Eq)]
pub struct InvalidTimestamp;

/// Matches clipstore.prune's cumulative window, including rows older than a single oversize row.
pub fn prune(rows: &[Row], max_count: usize, max_bytes: u64) -> Result<Vec<i64>, InvalidTimestamp> {
    if rows.iter().any(|r| !r.ts.is_finite()) { return Err(InvalidTimestamp); }
    let mut recent: Vec<_> = rows.iter().filter(|r| !r.pinned && !r.legacy).collect();
    recent.sort_unstable_by(|a, b| b.ts.partial_cmp(&a.ts).unwrap().then(b.id.cmp(&a.id)));
    let mut used = 0u128;
    Ok(recent.into_iter().enumerate().filter_map(|(index, row)| {
        used += u128::from(row.cost) + u128::from(row.protected_bytes);
        (index >= max_count || used > u128::from(max_bytes)).then_some(row.id)
    }).collect())
}

pub fn expire(rows: &[Row], cutoff: f64) -> Result<Vec<i64>, InvalidTimestamp> {
    if !cutoff.is_finite() || rows.iter().any(|r| !r.ts.is_finite()) { return Err(InvalidTimestamp); }
    Ok(rows.iter().filter(|r| !r.pinned && r.ts < cutoff).map(|r| r.id).collect())
}
