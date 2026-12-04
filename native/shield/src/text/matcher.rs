//! Ordered matcher for the checked-in rule programs. Only fixed source rules
//! execute here. Offsets, lookbehind and capture slots use Unicode scalars.
use super::{ascii_fold, rules, word};
use crate::Error;
use std::collections::HashSet;

pub(super) enum Atom { Range(u32,u32), Word, NonWord, Digit, Space, NonSpace }
pub(super) struct Class { pub fold: bool, pub neg: bool, pub atoms: &'static [Atom] }
pub(super) fn in_table(c: char, table: &[(u32,u32)]) -> bool {
    let n = c as u32;
    let i = table.partition_point(|&(_, last)| last < n);
    table.get(i).is_some_and(|&(first, _)| first <= n)
}
pub(super) fn decimal(c: char) -> Option<u32> {
    let n = c as u32;
    let i = rules::DECIMAL.partition_point(|&(_,last)|last<n);
    rules::DECIMAL.get(i).and_then(|&(first,_)| n.checked_sub(first)).map(|d| d%10)
}
impl Class {
    fn accepts(&self, c: char) -> bool {
        self.neg != self.atoms.iter().any(|atom| match *atom {
            Atom::Word => word(c), Atom::NonWord => !word(c), Atom::Digit => decimal(c).is_some(),
            Atom::Space => c.is_whitespace(), Atom::NonSpace => !c.is_whitespace(),
            Atom::Range(lo,hi) => {
                let contains = |v: char| (lo..=hi).contains(&(v as u32));
                contains(c) || self.fold && {
                    let lower = ascii_fold(c);
                    contains(lower) || contains(lower.to_ascii_uppercase())
                }
            }
        })
    }
}

#[derive(Clone, Copy)]
pub(super) enum Op {
    Run(usize,usize,usize), Split(usize,usize), Jump(usize), Save(usize),
    Look(usize,bool,bool), LineStart, End, ExactEnd, Boundary, Accept,
}

pub(super) struct Budget(usize);
impl Budget {
    pub fn new() -> Self { Self(32_000_000) }
    fn spend(&mut self, n: usize) -> Result<(),Error> {
        self.0 = self.0.checked_sub(n).ok_or(Error::Unavailable)?;
        Ok(())
    }
}

#[derive(Clone, Copy)]
struct State { pc: usize, pos: usize, captures: [usize;4] }
#[derive(Clone, Copy)]
pub(super) struct Hit { pub start: usize, pub end: usize, pub groups: [usize;4] }

// All predicates are independent of capture contents. For long searches,
// discard a duplicate (instruction, position) after its first ordered visit.
struct Visited { steps: usize, seen: HashSet<(usize,usize)> }
impl Visited {
    fn new() -> Self { Self {steps:0, seen:HashSet::new()} }
    fn duplicate(&mut self, pc: usize, pos: usize) -> bool {
        self.steps += 1;
        self.steps > 512 && !self.seen.insert((pc,pos))
    }
}
fn execute(id:usize, s:&[char], start:usize, budget:&mut Budget, visited:&mut Visited) -> Result<Option<Hit>,Error> {
    let code = rules::PROGRAMS[id];
    let mut st = State { pc:0, pos:start, captures:[0;4] };
    let mut alternatives: Vec<(State,usize)> = Vec::new();
    loop {
        budget.spend(1)?;
        // Limit peak scratch memory even when a fixed expression has many paths.
        if visited.seen.len() > 250_000 || alternatives.len() > 32_000 { return Err(Error::Unavailable); }
        let p = st.pos;
        if !visited.duplicate(st.pc,p) {
            let pass = match code[st.pc] {
                Op::Run(class,lo,hi) => {
                    let mut end = p;
                    let limit = s.len().min(p.saturating_add(hi));
                    while end < limit && rules::CLASSES[class].accepts(s[end]) { end += 1; }
                    budget.spend(end-p)?;
                    if end-p < lo { false } else {
                        if end-p > lo {
                            alternatives.push((State {pc:st.pc+1, pos:end-1, ..st}, p+lo));
                        }
                        st.pos=end; true
                    }
                }
                Op::Split(a,b) => {alternatives.push((State {pc:b,..st},p)); st.pc=a; continue;}
                Op::Jump(next) => {st.pc=next; continue;}
                Op::Save(slot) => {st.captures[slot]=p; true}
                Op::Look(child,behind,positive) => {
                    let at = p.checked_sub(usize::from(behind));
                    let hit = match at { Some(at) => execute(child,s,at,budget,&mut Visited::new())?.is_some(), None => false };
                    hit == positive
                }
                Op::LineStart => p==0 || s[p-1]=='\n',
                Op::End => p==s.len() || (p+1==s.len() && s[p]=='\n'),
                Op::ExactEnd => p==s.len(),
                Op::Boundary => (p>0 && word(s[p-1])) != s.get(p).is_some_and(|&c|word(c)),
                Op::Accept => return Ok(Some(Hit {start, end:p, groups:st.captures})),
            };
            if pass { st.pc+=1; continue; }
        }
        let Some((alt,floor))=alternatives.last_mut() else { return Ok(None) };
        st=*alt;
        if alt.pos>*floor { alt.pos-=1; } else { alternatives.pop(); }
    }
}
pub(super) fn anchored(id:usize,s:&[char],p:usize,b:&mut Budget)->Result<Option<Hit>,Error>{
    execute(id,s,p,b,&mut Visited::new())
}
pub(super) fn find(id:usize,s:&[char],from:usize,b:&mut Budget)->Result<Option<Hit>,Error>{
    // Each candidate restarts a search. Most fail in the first few instructions.
    // Avoid retaining a whole input-sized table for simple linear searches.
    for p in from..s.len() {
        if let Some(hit)=anchored(id,s,p,b)? {return Ok(Some(hit));}
    }
    Ok(None)
}
pub(super) fn hits(id:usize,s:&[char],b:&mut Budget)->Result<Vec<Hit>,Error>{
    let mut out=Vec::new();
    let mut next=0;
    while let Some(h)=find(id,s,next,b)? {
        debug_assert!(h.end>h.start);
        next=h.end; out.push(h);
    }
    Ok(out)
}
