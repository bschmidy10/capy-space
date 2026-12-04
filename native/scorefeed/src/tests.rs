use super::*;
fn game(home:&str,away:&str)->Value {
    fn team(id:&str,name:&str,score:&str)->Value {json!({"id":id,"name":name,"full":name,"abbr":"F","score":score,
        "record":"4-1","postgame_record":"4-1","winner":null})}
    json!({"id":"99","date":"2024-11-03T00:30:00+00:00","state":"post","completed":true,"detail":"Final",
        "_overtime":false,"home":team("1","Fixture Hawks",home),"away":team("2","Fixture Bears",away)})
}
#[test]
fn simultaneous_finals_retract_newer_correction_wins() {
    let day=Day::parse("2024-11-03").unwrap();
    let view=|a,b,at|game::public(&game(a,b),League::Nba,day,day,at,false);
    for (a,b) in [(view("20","17",200),view("20","21",200)),(view("20","21",200),view("20","17",200))]{
        let mut merged=a;
        game::merge(&mut merged,b,League::Nba);
        assert_eq!(merged["result_conflict"],true);
        for side in ["home","away"] { for field in ["score","winner","record","postgame_record"]{assert!(merged[side][field].is_null());}}
        game::merge(&mut merged,view("20","21",201),League::Nba);
        assert_eq!(merged["away"]["score"],"21");
        assert!(merged.get("result_conflict").is_none());
    }
}
#[test]
fn civil_dates_and_offsets() {
    assert!(Day::parse("2023-02-29").is_none());
    assert_eq!(Day::parse("2024-02-29").unwrap().plus(1).to_string(),"2024-03-01");
    assert_eq!(calendar::instant("2024-11-03T01:30:00-04:00").unwrap()+3600.0,
               calendar::instant("2024-11-03T01:30:00-05:00").unwrap());
    assert_eq!(calendar::instant("2024-03-10T23:30:00+05:45"),calendar::instant("2024-03-10T17:45:00Z"));
    assert!(calendar::instant("2024-02-30T18:00Z").is_none());
    assert!(calendar::instant("2024-03-10T18:00").is_none());
}
#[test]
fn cache_uses_local_game_day_and_revokes_mid_read() {
    use std::cell::Cell;
    let day=Day::parse("2024-11-02").unwrap();
    let db=Connection::memory().unwrap();
    db.execute_batch("CREATE TABLE subscriptions(league);INSERT INTO subscriptions VALUES ('nba');CREATE TABLE score_pages(league,source_day,fetched_at,games,failed)").unwrap();
    let now=calendar::instant("2024-11-03T01:00:00Z").unwrap();
    let mut insert=db.prepare("INSERT INTO score_pages VALUES ('nba','2024-11-02',?,?,0)").unwrap();
    insert.bind_i64(1,now as i64).unwrap();insert.bind_text(2,&json!([game("20","17")]).to_string()).unwrap();insert.step().unwrap();drop(insert);
    let zone=|s:i64|Some(Day((s-4*3600).div_euclid(86400)));
    let v=rows(&db,Query::Games,day,now,&zone,&||true).unwrap();
    assert_eq!(v["games"][0]["local_date"],"2024-11-02");
    assert_eq!(v["games"][0]["fetched_at"],now as i64);
    assert_eq!(v["feeds"]["nba"]["stale"],true);
    let checks=Cell::new(0);
    assert_eq!(rows(&db,Query::Games,day,now,&zone,&||{checks.set(checks.get()+1);checks.get()<3}),Err(Error::Locked));
}
