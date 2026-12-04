use crate::{calendar::instant, League};
use serde_json::{json, Value};

const SIDES:[&str;2]=["home","away"];
const FIELDS:[&str;8]=["id","full","name","abbr","score","winner","record","postgame_record"];

fn digits(s:&str,max:usize)->bool {
    !s.is_empty() && s.len()<=max && s.bytes().all(|b|b.is_ascii_digit())
}
fn record(s:&str)->bool {
    (2..=3).contains(&s.split('-').count()) && s.split('-').all(|n|digits(n,3))
}
fn clean(v:&Value,max:usize)->bool {
    v.as_str().is_some_and(|s|!s.trim().is_empty() && s.chars().count()<=max &&
        s.chars().all(|c|c!='<' && c!='>' && crate::printable::allowed(c)))
}
fn nullable(v:Option<&Value>,check:fn(&str)->bool)->bool {
    v.is_some_and(|v|v.is_null() || v.as_str().is_some_and(check))
}
pub(crate) fn valid(g:&Value,day:crate::Day)->Option<f64> {
    let time=instant(g["date"].as_str()?)?;
    if !g["id"].as_str().is_some_and(|s|digits(s,16)) || !clean(&g["detail"],100)
        || ((time.floor() as i64).div_euclid(86400) - day.0).abs()>1
        || !matches!(g["state"].as_str(),Some("pre"|"in"|"post"))
        || !g["completed"].is_boolean() || !g["_overtime"].is_boolean()
        || g.get("_watch_until").is_some_and(|v|v.as_i64().is_none()) {return None;}
    if let Some(baselines)=g.get("_pending") {
        if baselines.as_object()?.iter().any(|(key,v)|!SIDES.contains(&key.as_str()) ||
            !nullable(Some(v),record)) {return None;}
    }
    for key in SIDES {
        let side=&g[key];
        if !side["id"].as_str().is_some_and(|s|digits(s,16)) ||
           !clean(&side["name"],96) || !clean(&side["full"],96) || !clean(&side["abbr"],12) ||
           !side.get("winner").is_some_and(|v|v.is_boolean() || v.is_null()) ||
           !nullable(side.get("score"),|s|digits(s,3)) ||
           !nullable(side.get("record"),record) || !nullable(side.get("postgame_record"),record) ||
           (!side["postgame_record"].is_null() && g["completed"]!=true) ||
           (g["completed"]==true && (g["state"]!="post" || side["score"].is_null())) {return None;}
    }
    Some(time)
}

#[derive(Copy,Clone,PartialEq,Eq)]
enum Outcome {Home,Away,Tie,Conflict}
impl Outcome {fn wins(self,key:&str)->bool {matches!((self,key),(Self::Home,"home")|(Self::Away,"away"))}}
fn score(side:&Value)->Option<u16> {side["score"].as_str()?.parse().ok()}
fn outcome(g:&Value,league:League)->Option<Outcome> {
    if g["result_conflict"]==true {return Some(Outcome::Conflict);}
    if g["state"]!="post" {return None;}
    if SIDES.iter().all(|s|g[s]["winner"]==true) {return Some(Outcome::Conflict);}
    if g["completed"]!=true {return None;}
    let res=match score(&g["home"])?.cmp(&score(&g["away"])?) {
        std::cmp::Ordering::Greater=>Outcome::Home,std::cmp::Ordering::Less=>Outcome::Away,
        _ if league==League::Nfl=>Outcome::Tie,_=>Outcome::Conflict,
    };
    if SIDES.iter().any(|s|g[s]["winner"].as_bool().is_some_and(|w|w!=res.wins(s))) {Some(Outcome::Conflict)}else{Some(res)}
}

fn disagree(first:&Value,second:&Value,league:League)->bool {
    let a=outcome(first,league); let b=outcome(second,league);
    if [a,b].contains(&Some(Outcome::Conflict)) {return true;}
    let Some(known)=a.or(b) else {return false;};
    if first["state"]!="post" || second["state"]!="post" {return false;}
    SIDES.iter().any(|s|{
        let (x,y)=(&first[s],&second[s]);
        x["id"]!=y["id"] || score(x).zip(score(y)).is_some_and(|(i,j)|i!=j)
            || [x,y].iter().any(|t|t["winner"].as_bool().is_some_and(|w|w!=known.wins(s)))
    })
}
fn retract(g:&mut Value) {
    g["result_conflict"]=json!(true);g["completed"]=json!(false);g["detail"]=json!("");
    for side in SIDES {for key in ["score","winner","postgame_record","record"] {g[side][key]=Value::Null;}}
}
pub(crate) fn public(g:&Value,league:League,source:crate::Day,local:crate::Day,at:i64,stale:bool)->Value {
    let mut view=json!({"league":league.id(),"local_date":local.to_string(),"source":"ESPN",
        "source_url":format!("https://site.api.espn.com/apis/site/v2/sports/{}/{}/scoreboard?dates={}",league.sport(),league.id(),source.to_string().replace('-',"")),
        "fetched_at":at,"stale":stale});
    for key in ["id","date","state","completed","detail"] {view[key]=g[key].clone();}
    for s in SIDES {for k in FIELDS {view[s][k]=g[s][k].clone();}}
    match outcome(g,league) {
        Some(Outcome::Conflict)=>retract(&mut view),
        None if g["completed"]==true=>{view["completed"]=json!(false);view["detail"]=json!("");}
        _=>()
    }
    view
}
pub(crate) fn merge(current:&mut Value,mut incoming:Value,league:League) {
    let first=current["fetched_at"].as_i64();
    let next=incoming["fetched_at"].as_i64();
    if first!=next {if next>first {*current=incoming;} return;}
    if disagree(current,&incoming,league) {retract(current);return;}
    if current["completed"]!=true && incoming["completed"]==true {std::mem::swap(current,&mut incoming);}
    for side in SIDES {for k in ["record","postgame_record"] {
        if !current[side][k].is_null() && !incoming[side][k].is_null() && current[side][k]!=incoming[side][k] {
            current[side][k]=Value::Null;
        }
    }}
}

fn advances(before:&str,after:&str,result:Outcome,side:&str,league:League,ot:bool)->bool {
    fn parts(s:&str)->Option<Vec<u16>> {
        if !record(s) {return None;}
        s.split('-').map(|n|n.parse().ok()).collect()
    }
    let (Some(mut old),Some(mut new))=(parts(before),parts(after)) else {return false;};
    let len=if matches!(league,League::Nfl|League::Nhl){3}else{2};
    if league==League::Nfl {old.resize(3,0);new.resize(3,0);}
    if old.len()!=len || new.len()!=len {return false;}
    let index=if result.wins(side){0}else if result==Outcome::Tie || (league==League::Nhl && ot){2}else{1};
    old[index]+=1;old==new
}
// Only normalized observations enter here. A change to the matchup, winner, score,
// or overtime classification must never inherit a verified postgame record.
pub fn observe(game:&mut Value,previous:&Value,league:League,now:i64){
    let same=previous.is_object() && SIDES.iter().all(|s|game[s]["id"]==previous[s]["id"]);
    if same && (previous["_retracted"]==true || (previous["state"]=="post" && game["state"]!="post")) {
        game["_retracted"]=json!(true); return;
    }
    let Some(result)=outcome(game,league) else {return;};
    if result==Outcome::Conflict {return;}
    let mut baselines=Value::Null;
    if same && matches!(previous["state"].as_str(),Some("pre"|"in")) {
        game["_watch_until"]=json!(now.saturating_add(900));
        for s in SIDES {baselines[s]=previous[s]["record"].clone();}
    } else if same && previous["completed"]==true {
        let until=previous["_watch_until"].as_i64().unwrap_or(0);
        game["_watch_until"]=json!(until);
        if outcome(previous,league)==Some(result) && previous["_overtime"]==game["_overtime"] &&
            SIDES.iter().all(|s|game[s]["score"]==previous[s]["score"]) {
            for s in SIDES {game[s]["postgame_record"]=previous[s]["postgame_record"].clone();}
            if now<until {baselines=previous["_pending"].clone();}
        }
    } else if game["date"].as_str().and_then(instant).is_some_and(|start|(0.0..21600.0).contains(&(now as f64-start))) {
        game["_watch_until"]=json!(now.saturating_add(900));
    }
    for s in SIDES {
        let Some(before)=baselines[s].as_str() else {continue;};
        let after=game[s]["record"].as_str();
        if after.is_some_and(|a|advances(before,a,result,s,league,game["_overtime"]==true)){
            game[s]["postgame_record"]=game[s]["record"].clone();
        }else if after.is_none() || after==Some(before){game["_pending"][s]=json!(before);}
    }
}
