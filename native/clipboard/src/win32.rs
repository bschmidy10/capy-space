//! All native clipboard calls are confined to an explicitly constructed port on its owning thread.
use crate::{formats::{Block, Format, WindowsFormat, PRIVACY_FLAGS}, transfer::{Fault,Publisher,Result}, watch::{self,Foreground,Reader}};
use std::{marker::PhantomData,ptr::{null,null_mut},rc::Rc};
use windows_sys::Win32::{Foundation::*,Graphics::Gdi::*,System::{DataExchange::*,Memory::*,Threading::*,StationsAndDesktops::*},UI::WindowsAndMessaging::*};

fn wide(s:&str)->Vec<u16>{s.encode_utf16().chain([0]).collect()}
fn registered(s:&str)->Result<u32>{let n=unsafe{RegisterClipboardFormatW(wide(s).as_ptr())};if n==0{Err(Fault::Unavailable)}else{Ok(n)}}
fn fmt(f:Format)->Result<u32>{
    Ok(match f{
        Format::Bitmap=>2,Format::Dib=>8,Format::UnicodeText=>13,Format::FileDrop=>15,Format::DibV5=>17,
        Format::Html=>registered("HTML Format")?,Format::Png=>registered("PNG")?,Format::MimePng=>registered("image/png")?,
        Format::MimeBmp=>registered("image/bmp")?,Format::Jfif=>registered("JFIF")?,Format::Jpeg=>registered("JPEG")?,Format::MimeJpeg=>registered("image/jpeg")?,
    })
}
pub fn sequence()->u32{unsafe{GetClipboardSequenceNumber()}}
pub fn owner()->Option<(usize,u32)>{
    let h=unsafe{GetClipboardOwner()};let mut pid=0;
    (!h.is_null()&&unsafe{GetWindowThreadProcessId(h,&mut pid)}!=0&&pid!=0).then_some((h as usize,pid))
}
/// A shared process may own many independent windows. A matching PID alone cannot attribute the copy.
pub fn verified_owner(fg:&Foreground)->Option<(usize,u32)>{
    let owner=owner()?;
    if !watch::owner_is_source(fg,owner){return None;}
    let window=owner.0 as HWND;
    let foreground=fg.hwnd as HWND;
    (window==foreground || unsafe{GetAncestor(window,GA_ROOTOWNER)}==foreground ||
        unsafe{IsChild(foreground,window)}!=0).then_some(owner)
}
fn object_name(h:HANDLE)->Result<String>{
    let mut v=[0u16;256];let mut used=0;
    if h.is_null()||unsafe{GetUserObjectInformationW(h,UOI_NAME,v.as_mut_ptr().cast(),512,&mut used)}==0||!(2..=512).contains(&used){return Err(Fault::Denied);}
    String::from_utf16(&v[..(used as usize/2-1)]).map_err(|_|Fault::Denied)
}

pub fn foreground()->Result<Foreground>{inspect(true)}
pub fn destination()->Result<Foreground>{inspect(false)}
fn inspect(capture:bool)->Result<Foreground>{
    unsafe{
        if !object_name(GetProcessWindowStation())?.eq_ignore_ascii_case("WinSta0") || !object_name(GetThreadDesktop(GetCurrentThreadId()))?.eq_ignore_ascii_case("Default"){return Err(Fault::Denied);}
        let input=OpenInputDesktop(0,0,DESKTOP_READOBJECTS);
        if input.is_null(){return Err(Fault::Denied);}
        let d=object_name(input);CloseDesktop(input);
        if !d?.eq_ignore_ascii_case("Default"){return Err(Fault::Denied);}
        let h=GetForegroundWindow();let mut pid=0;
        let tid=GetWindowThreadProcessId(h,&mut pid);
        if h.is_null() || pid==0 || tid==0 || GetAncestor(h,GA_ROOT)!=h || IsWindowVisible(h)==0 || IsIconic(h)!=0
            || !object_name(GetThreadDesktop(tid))?.eq_ignore_ascii_case("Default"){return Err(Fault::Denied);}
        let mut affinity=0;
        if capture && (GetWindowDisplayAffinity(h,&mut affinity)==0 || affinity!=0){return Err(Fault::Denied);}
        let process=OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,0,pid);
        if process.is_null(){return Err(Fault::Denied);}
        let mut times=[FILETIME::default();4];let p=times.as_mut_ptr();
        let mut path=[0u16;2048];let mut len=path.len() as u32;
        let ok=GetProcessTimes(process,p,p.add(1),p.add(2),p.add(3))!=0 && QueryFullProcessImageNameW(process,0,path.as_mut_ptr(),&mut len)!=0;
        CloseHandle(process);
        if !ok || len==0 || len as usize>=path.len(){return Err(Fault::Denied);}
        let mut title=[0u16;2048];
        let n=GetWindowTextW(h,title.as_mut_ptr(),title.len() as i32);
        let mut confirm=0;
        if n<=0||n as usize>=title.len()-1||GetForegroundWindow()!=h||GetWindowThreadProcessId(h,&mut confirm)!=tid||pid!=confirm{return Err(Fault::Changed);}
        Ok(Foreground{hwnd:h as usize,pid,tid,birth:(u64::from(times[0].dwHighDateTime)<<32)|u64::from(times[0].dwLowDateTime),
            exe:String::from_utf16(&path[..len as usize]).map_err(|_|Fault::Denied)?,
            title:String::from_utf16(&title[..n as usize]).map_err(|_|Fault::Denied)?})
    }
}

pub struct Port { window:HWND, opened:bool, listening:bool,_thread:PhantomData<Rc<()>> }
impl Port{
    pub fn new()->Result<Self>{
        let h=unsafe{CreateWindowExW(0,wide("STATIC").as_ptr(),wide("").as_ptr(),0,0,0,0,0,HWND_MESSAGE,null_mut(),null_mut(),null())};
        if h.is_null(){return Err(Fault::Unavailable);}Ok(Self{window:h,opened:false,listening:false,_thread:PhantomData})
    }
    fn open_native(&mut self)->bool{if self.opened{return false;}self.opened=unsafe{OpenClipboard(self.window)}!=0;self.opened}
    fn close_native(&mut self)->bool{if !self.opened{return false;}let ok=unsafe{CloseClipboard()}!=0;if ok{self.opened=false;}ok}
    pub fn listen(&mut self)->Result<()>{
        self.listening=unsafe{AddClipboardFormatListener(self.window)}!=0;
        if self.listening{Ok(())}else{Err(Fault::Unavailable)}
    }
    pub fn next_notification(&self)->Result<bool>{
        let wait=unsafe{MsgWaitForMultipleObjectsEx(0,null(),watch::WAIT.as_millis() as u32,QS_ALLINPUT,MWMO_INPUTAVAILABLE)};
        if wait==WAIT_FAILED{return Err(Fault::Unavailable);}
        let mut pending=false;let mut msg=MSG::default();
        unsafe{while PeekMessageW(&mut msg,null_mut(),0,0,PM_REMOVE)!=0{
            if msg.message==WM_QUIT{return Err(Fault::Unavailable);}
            if msg.hwnd==self.window && msg.message==WM_CLIPBOARDUPDATE{pending=true;}else{DispatchMessageW(&msg);}
        }}Ok(pending)
    }
    fn retire_window(&mut self){
        if self.opened{self.close_native();}
        if self.listening{unsafe{RemoveClipboardFormatListener(self.window);}self.listening=false;}
        if !self.window.is_null(){unsafe{DestroyWindow(self.window);}self.window=null_mut();}
    }
}
impl Drop for Port {fn drop(&mut self){self.retire_window();}}

pub struct Allocation {format:u32,handle:HGLOBAL}
impl Drop for Allocation{fn drop(&mut self){if !self.handle.is_null(){unsafe{GlobalFree(self.handle);}}}}
impl Publisher for Port {
    type Allocation=Allocation;
    fn allocate(&self,b:Block)->Result<Allocation>{
        let format=match b.format{WindowsFormat::Standard(n)=>n,WindowsFormat::Registered(s)=>registered(s)?};
        let handle=unsafe{GlobalAlloc(GMEM_MOVEABLE|GMEM_ZEROINIT,b.bytes.len())};
        if handle.is_null(){return Err(Fault::Unavailable);}
        let allocation=Allocation{format,handle};
        let addr=unsafe{GlobalLock(handle)};if addr.is_null(){return Err(Fault::Unavailable);}
        unsafe{std::ptr::copy_nonoverlapping(b.bytes.as_ptr(),addr.cast(),b.bytes.len());GlobalUnlock(handle);}
        Ok(allocation)
    }
    fn open(&mut self)->bool{self.open_native()}
    fn empty(&mut self)->bool{self.opened&&unsafe{EmptyClipboard()}!=0}
    fn put(&mut self,b:&mut Allocation)->bool{
        if !self.opened || unsafe{SetClipboardData(b.format,b.handle)}.is_null(){return false;}
        b.handle=null_mut();true
    }
    fn close(&mut self)->bool{self.close_native()}
    fn owner_matches(&self)->bool{unsafe{GetClipboardOwner()==self.window}}
    fn sequence(&self)->u32{sequence()}
    fn retire(&mut self){self.retire_window();}
}

fn read_global(format:u32,max:usize,prefix:bool)->Result<Vec<u8>>{
    let h=unsafe{GetClipboardData(format)};if h.is_null(){return Err(Fault::Invalid);}
    let size=unsafe{GlobalSize(h)};
    if size==0 || (!prefix&&size>max){return Err(Fault::Invalid);}
    let ptr=unsafe{GlobalLock(h)};if ptr.is_null(){return Err(Fault::Unavailable);}
    let value=unsafe{std::slice::from_raw_parts(ptr.cast::<u8>(),size.min(max)).to_vec()};
    unsafe{GlobalUnlock(h);}Ok(value)
}

fn bitmap()->Result<Vec<u8>>{
    unsafe{
        let handle=GetClipboardData(2);let mut bm=BITMAP::default();
        let len=std::mem::size_of::<BITMAP>() as i32;
        if handle.is_null() || GetObjectW(handle,len,(&mut bm as *mut BITMAP).cast())!=len ||
            !crate::valid_image_dimensions(bm.bmWidth as u32,bm.bmHeight as u32){return Err(Fault::Invalid);}
        let mut info=BITMAPINFO::default();
        info.bmiHeader.biSize=40;info.bmiHeader.biWidth=bm.bmWidth;info.bmiHeader.biHeight= -bm.bmHeight;
        info.bmiHeader.biPlanes=1;info.bmiHeader.biBitCount=24;
        let size=((bm.bmWidth as usize*3+3)&!3)*bm.bmHeight as usize;
        let mut out=vec![0u8;40+size];
        let dc=CreateCompatibleDC(null_mut());if dc.is_null(){return Err(Fault::Unavailable);}
        let rows=GetDIBits(dc,handle,0,bm.bmHeight as u32,out[40..].as_mut_ptr().cast(),&mut info,DIB_RGB_COLORS);
        DeleteDC(dc);if rows!=bm.bmHeight{return Err(Fault::Invalid);}
        std::ptr::copy_nonoverlapping((&info.bmiHeader as *const BITMAPINFOHEADER).cast::<u8>(),out.as_mut_ptr(),40);
        Ok(out)
    }
}
impl Reader for Port{
    fn open(&mut self)->bool{self.open_native()}
    fn close(&mut self)->bool{self.close_native()}
    fn permission(&self)->Result<()>{
        if !self.opened{return Err(Fault::Unavailable);}
        for (name,_) in &PRIVACY_FLAGS[..2] {
            if unsafe{IsClipboardFormatAvailable(registered(name)?)}!=0{return Err(Fault::Denied);}
        }
        let hist=registered(PRIVACY_FLAGS[2].0)?;
        if unsafe{IsClipboardFormatAvailable(hist)}!=0 {watch::marker(false,false,Some(&read_global(hist,4,true)?))?;}
        Ok(())
    }
    fn offered(&self,f:Format)->Result<bool>{Ok(self.opened && unsafe{IsClipboardFormatAvailable(fmt(f)?)}!=0)}
    fn bytes(&self,f:Format,n:usize)->Result<Vec<u8>>{
        if !self.opened{return Err(Fault::Unavailable);}
        if f==Format::Bitmap{bitmap()}else{read_global(fmt(f)?,n,f==Format::UnicodeText)}
    }
}
