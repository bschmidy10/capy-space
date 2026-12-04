//! Read-only view of the existing scoreboard cache. No scheduler or network client.
mod calendar;
mod game;
mod printable;
#[cfg(test)] mod tests;
#[cfg(windows)] mod ffi;
pub use calendar::Day;
#[cfg(windows)] pub use calendar::local_day;
pub use game::observe;
use capy_db::{Connection,Step,Value as Cell};
use serde_json::{json,Value};
use std::collections::{HashMap,HashSet};

#[derive(Debug,Clone,Copy,PartialEq,Eq)]
pub enum Query {Status,Games}
impl Query {
    pub fn route(path:&str)->Option<Self> {match path {
        "/api/utilities/plugins/sports-status"=>Some(Self::Status),
        "/api/utilities/plugins/sports-games"=>Some(Self::Games), _=>None}}
}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum League {Nhl,Nba,Nfl,Mlb,Wnba}
const LEAGUES:[League;5]=[League::Nhl,League::Nba,League::Nfl,League::Mlb,League::Wnba];
impl League {
    pub fn id(self)->&'static str {match self {Self::Nhl=>"nhl",Self::Nba=>"nba",Self::Nfl=>"nfl",Self::Mlb=>"mlb",Self::Wnba=>"wnba"}}
    fn sport(self)->&'static str {match self {Self::Nhl=>"hockey",Self::Nba|Self::Wnba=>"basketball",Self::Nfl=>"football",Self::Mlb=>"baseball"}}
    pub fn parse(id:&str)->Option<Self>{LEAGUES.into_iter().find(|l|l.id()==id)}
}

#[derive(Debug,PartialEq,Eq)]
pub enum Error {Locked,Storage}
impl From<capy_db::Error> for Error {fn from(_:capy_db::Error)->Self {Error::Storage}}
type Result<T>=std::result::Result<T,Error>;
fn check(current:&impl Fn()->bool)->Result<()> {if current(){Ok(())}else{Err(Error::Locked)}}
fn empty(q:Query,day:Day,healthy:bool)->Value {
    let mut v=json!({"available":LEAGUES.map(League::id),"leagues":[],"healthy":healthy,"feeds":{},"today":day.to_string()});
    if q==Query::Games {v["games"]=json!([]);} v
}
fn cadence(games:&[(Value,f64)],at:f64)->f64 {
    let mut due=900.0f64;
    for (g,start) in games {
        if g["state"]=="in" || g["_watch_until"].as_i64().unwrap_or(0) as f64>at {return 60.0;}
        if g["state"]=="pre" && start+28800.0>=at {due=due.min((start.trunc()-900.0-at).max(60.0));}
    }
    due
}

fn rows(db:&Connection,query:Query,day:Day,now:f64,local:&impl Fn(i64)->Option<Day>,current:&impl Fn()->bool)->Result<Value> {
    let mut result=empty(query,day,true);
    let mut subscriptions=db.prepare("SELECT league FROM main.subscriptions LIMIT 6")?;
    let mut enabled=HashSet::new();
    while subscriptions.step()?==Step::Row {
        let Cell::Text(id)=subscriptions.column(0)? else{return Err(Error::Storage);};
        if League::parse(&id).is_none(){return Err(Error::Storage);} enabled.insert(id);
    }
    for league in LEAGUES {
        if !enabled.contains(league.id()) {continue;}
        result["leagues"].as_array_mut().unwrap().push(json!(league.id()));
        let mut by_id=HashMap::<String,usize>::new();
        let mut public=Vec::new();
        let (mut stale,mut failed)=(false,false);
        let mut times=Vec::new();
        // Defer reading the page cell until its length has passed the original SQLite limit.
        let mut page=db.prepare("SELECT fetched_at,failed,CASE WHEN length(CAST(games AS BLOB))<=204800 THEN games END FROM main.score_pages WHERE league=? AND source_day=?")?;
        for offset in -2..=2 {
            check(current)?;
            let source=day.plus(offset);
            page.reset()?;page.bind_text(1,league.id())?;page.bind_text(2,&source.to_string())?;
            if page.step()?==Step::Done {stale=true;continue;}
            let page_failed=match page.column(1)? {Cell::Integer(n)=>n!=0,Cell::Null=>false,_=>return Err(Error::Storage)};
            failed|=page_failed;
            let at=match page.column(0)? {
                Cell::Null=>{stale=true;continue;},
                Cell::Integer(n) if n>=0=>n,
                _=>{stale=true;failed=true;continue;}
            };
            let loaded=match page.column(2)? {
                Cell::Text(raw)=>serde_json::from_str::<Vec<Value>>(&raw).ok(),
                Cell::Blob(raw)=>serde_json::from_slice::<Vec<Value>>(&raw).ok(),_=>None
            };
            let games=loaded.filter(|v|v.len()<=100).and_then(|v|v.into_iter().map(|g| {
                game::valid(&g,source).map(|start|(g,start))
            }).collect::<Option<Vec<_>>>());
            let Some(games)=games else {stale=true;failed=true;continue;};
            times.push(at);
            let age=now-at as f64;
            let page_stale=page_failed || !(0.0..=2.0*cadence(&games,at as f64).min(cadence(&games,now))).contains(&age);
            stale|=page_stale;
            if query==Query::Games && (0.0..=259200.0).contains(&age) {
                for (g,instant) in games {
                    let local=local(instant.floor() as i64).ok_or(Error::Storage)?;
                    if (local.0-day.0).abs()>1 {continue;}
                    let view=game::public(&g,league,source,local,at,page_stale);
                    let gid=g["id"].as_str().ok_or(Error::Storage)?;
                    match by_id.get(gid) {
                        Some(&index)=>game::merge(&mut public[index],view,league),
                        None=>{by_id.insert(gid.to_owned(),public.len());public.push(view);}
                    }
                }
            }
        }
        let covered=times.len()==5;
        result["feeds"][league.id()]=json!({"stale":stale,"error":failed.then_some("Could not verify a fresh ESPN scoreboard."),
            "fetched_at":times.iter().max(),"start_date":covered.then(||day.plus(-1).to_string()),
            "end_date":covered.then(||day.plus(1).to_string())});
        if let Some(games)=result.get_mut("games").and_then(Value::as_array_mut){games.extend(public);}
    }
    check(current)?;Ok(result)
}

/// The data directory and time come from the trusted host. No path is accepted from the UI.
#[cfg(windows)]
pub fn read(data:&std::path::Path,query:Query,day:Day,now:f64,current:impl Fn()->bool)->Result<Value>{
    use capy_history::store::{AccessError,LocalPathPin};
    check(&current)?;
    let work=||->Result<Value>{
        let mut pins=Vec::new();
        let sidecars=||->Result<Vec<LocalPathPin>>{
            let mut set=Vec::new();
            for suffix in ["-journal","-wal","-shm"]{
                match LocalPathPin::open(&data.join(format!("scorefeed.sqlite3{suffix}")),false) {
                    Ok(pin)=>set.push(pin),Err(AccessError::Missing)=>(),Err(_)=>return Err(Error::Storage)
                }
            }
            Ok(set)
        };
        pins.extend(sidecars()?);
        let main=match LocalPathPin::open(&data.join("scorefeed.sqlite3"),false){
            Ok(pin)=>pin,Err(AccessError::Missing)=>return Ok(empty(query,day,true)),Err(_)=>return Err(Error::Storage)
        };
        let path=main.path();
        if std::fs::metadata(path).map_err(|_|Error::Storage)?.len()>8*1024*1024{return Err(Error::Storage);}
        check(&current)?;
        let db=Connection::open(path,true)?;
        db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; PRAGMA temp_store=MEMORY; BEGIN; SELECT 1 FROM main.sqlite_schema LIMIT 1")?;
        pins.extend(sidecars()?);
        rows(&db,query,day,now,&local_day,&current)
    };
    let result=work();
    check(&current)?;
    match result {Err(Error::Storage)=>Ok(empty(query,day,false)),v=>v}
}
