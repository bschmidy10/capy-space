//! Gregorian calendar days are separate from UTC instants and ESPN source dates.
use std::fmt;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct Day(pub(crate) i64);

impl Day {
    pub fn new(year: i64, month: i64, day: i64) -> Option<Self> {
        if !(1..=9999).contains(&year) || !(1..=12).contains(&month) || !(1..=31).contains(&day) {return None;}
        let y=year-i64::from(month<=2);
        let era=y.div_euclid(400);
        let yoe=y-era*400;
        let doy=(153*(month+if month>2 {-3} else {9})+2)/5+day-1;
        let result=Day(era*146097+yoe*365+yoe/4-yoe/100+doy-719468);
        (result.ymd()==(year,month,day)).then_some(result)
    }
    pub fn parse(s:&str)->Option<Self> {
        let b=s.as_bytes();
        if b.len()!=10 || b[4]!=b'-' || b[7]!=b'-' {return None;}
        Self::new(num(&b[..4])?,num(&b[5..7])?,num(&b[8..])?)
    }
    fn ymd(self)->(i64,i64,i64) {
        let z=self.0+719468;
        let era=z.div_euclid(146097);
        let doe=z.rem_euclid(146097);
        let yoe=(doe-doe/1460+doe/36524-doe/146096)/365;
        let doy=doe-(365*yoe+yoe/4-yoe/100);
        let mp=(5*doy+2)/153;
        let m=mp+if mp<10 {3} else {-9};
        (yoe+era*400+i64::from(m<=2),m,doy-(153*mp+2)/5+1)
    }
    pub fn plus(self,days:i64)->Self {Day(self.0+days)}
}
impl fmt::Display for Day {
    fn fmt(&self,f:&mut fmt::Formatter<'_>)->fmt::Result {
        let (y,m,d)=self.ymd();write!(f,"{y:04}-{m:02}-{d:02}")
    }
}
fn num(b:&[u8])->Option<i64> {
    if b.is_empty() || !b.iter().all(u8::is_ascii_digit) {return None;}
    b.iter().try_fold(0i64,|n,c|n.checked_mul(10)?.checked_add(i64::from(c-b'0')))
}
// Parse persisted ISO timestamps including explicit offsets and fractional seconds.
pub(crate) fn instant(s:&str)->Option<f64> {
    if s.len()>40 || !s.is_ascii() {return None;}
    let day=Day::parse(s.get(..10)?)?;
    if !matches!(s.as_bytes().get(10),Some(b'T'|b' ')) {return None;}
    let rest=s.get(11..)?;
    let split=rest.find(['Z','+','-'])?;
    let (clock,zone)=rest.split_at(split);
    fn hms(text:&str)->Option<f64> {
        let (main,frac)=text.split_once(['.',',']).map_or((text,None),|(a,b)|(a,Some(b)));
        let mut fields=main.split(':');
        let component=|s:&str| (s.len()==2).then(||num(s.as_bytes())).flatten();
        let hour=component(fields.next()?)?;
        let min=component(fields.next().unwrap_or("00"))?;
        let sec=component(fields.next().unwrap_or("00"))?;
        if hour>=24 || min>=60 || sec>=60 || fields.next().is_some() {return None;}
        let fraction=if let Some(f)=frac {
            if f.is_empty() || !f.bytes().all(|x|x.is_ascii_digit()) {return None;}
            let n=f.len().min(6); num(&f.as_bytes()[..n])? as f64 /10f64.powi(n as i32)
        }else{0.0};
        Some((hour*3600+min*60+sec) as f64+fraction)
    }
    let offset=if zone=="Z" {0.0} else {
        let sign=match zone.as_bytes().first()?{b'+'=>1.0,b'-'=>-1.0,_=>return None};
        sign*hms(&zone[1..])?
    };
    Some((day.0*86400) as f64+hms(clock)?-offset)
}

#[cfg(windows)]
pub fn local_day(seconds:i64)->Option<Day> {
    use windows_sys::Win32::{Foundation::SYSTEMTIME,System::Time::SystemTimeToTzSpecificLocalTimeEx};
    let (year,month,day)=Day(seconds.div_euclid(86400)).ymd();
    let time=seconds.rem_euclid(86400);
    let utc=SYSTEMTIME {wYear:year.try_into().ok()?, wMonth:month as _, wDay:day as _, wDayOfWeek:0,
        wHour:(time/3600) as _,wMinute:(time/60%60) as _,wSecond:(time%60) as _,wMilliseconds:0};
    let mut local=SYSTEMTIME::default();
    if unsafe {SystemTimeToTzSpecificLocalTimeEx(std::ptr::null(),&utc,&mut local)}==0 {return None;}
    Day::new(local.wYear.into(),local.wMonth.into(),local.wDay.into())
}
