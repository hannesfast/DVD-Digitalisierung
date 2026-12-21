// dvdreset: meldet das DVD-Laufwerk per Software neu am USB-Bus an (wirkt wie Kabel ab und wieder an). Das beendet
// Zugriffe, die im Laufwerk feststecken; macOS wiederholt sie sonst bis zu 20-mal je 30 s ("Retry Count" in ioreg).
// Danach hält es macOS davon ab, die Disc einzuhängen und wieder in die Schadstelle zu laufen, bis die Eingabe endet.
// Das USB-Gerät wird vom DVD-Laufwerk aus nach oben gesucht, damit nie ein anderes Gerät getroffen wird.
// Ausgabe "ok" nach dem Neuanmelden, sonst eine Fehlermeldung.
#include <stdio.h>
#include <unistd.h>
#include <poll.h>
#include <CoreFoundation/CoreFoundation.h>
#include <DiskArbitration/DiskArbitration.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/IOCFPlugIn.h>
#include <IOKit/usb/IOUSBLib.h>
static DADissenterRef cb(DADiskRef d,void*c){
  CFDictionaryRef i=DADiskCopyDescription(d); int disc=0;
  if(i){CFStringRef k=CFDictionaryGetValue(i,kDADiskDescriptionMediaKindKey);
    disc=k&&(CFEqual(k,CFSTR("IODVDMedia"))||CFEqual(k,CFSTR("IOCDMedia"))||CFEqual(k,CFSTR("IOBDMedia"))); CFRelease(i);}
  return disc?DADissenterCreate(NULL,kDAReturnNotPermitted,CFSTR("Disc wird direkt gelesen")):NULL;}
static int neu(void){
  // je nach Laufwerk heißt der Dienst anders (Blu-ray, DVD, nur CD)
  const char*art[]={"IODVDServices","IOBDServices","IOCompactDiscServices"}; io_service_t s=0,x;
  for(int i=0;i<3;i++){ io_iterator_t it; if(IOServiceGetMatchingServices(kIOMainPortDefault,IOServiceMatching(art[i]),&it))continue;
    while((x=IOIteratorNext(it))){ if(s&&!IOObjectIsEqualTo(s,x)){puts("mehrere DVD-Laufwerke");return 1;} s=x; } }
  if(!s){puts("kein DVD-Laufwerk");return 1;}
  io_registry_entry_t e=s,p; while(!IOObjectConformsTo(e,"IOUSBHostDevice")){
    if(IORegistryEntryGetParentEntry(e,kIOServicePlane,&p)){puts("Laufwerk hängt nicht am USB");return 1;} e=p; }
  IOCFPlugInInterface**pl;SInt32 sc; IOReturn k=IOCreatePlugInInterfaceForService(e,kIOUSBDeviceUserClientTypeID,kIOCFPlugInInterfaceID,&pl,&sc);
  if(k){printf("kein Zugriff 0x%x\n",k);return 1;}
  IOUSBDeviceInterface187**d=NULL; (*pl)->QueryInterface(pl,CFUUIDGetUUIDBytes(kIOUSBDeviceInterfaceID187),(LPVOID)&d);
  if(!d){puts("keine Schnittstelle");return 1;}
  k=(*d)->USBDeviceOpen(d); if(k)k=(*d)->USBDeviceOpenSeize(d);
  if(k){printf("nicht zu öffnen 0x%x\n",k);return 1;}
  k=(*d)->USBDeviceReEnumerate(d,0); (*d)->USBDeviceClose(d);
  if(k){printf("Neuanmelden fehlgeschlagen 0x%x\n",k);return 1;}
  return 0;}
int main(void){
  DASessionRef s=DASessionCreate(NULL); DARegisterDiskMountApprovalCallback(s,NULL,cb,NULL);
  DASessionScheduleWithRunLoop(s,CFRunLoopGetCurrent(),kCFRunLoopDefaultMode); CFRunLoopRunInMode(kCFRunLoopDefaultMode,0.5,false);
  if(neu()){fflush(stdout);return 1;}
  puts("ok"); fflush(stdout);
  for(;;){ CFRunLoopRunInMode(kCFRunLoopDefaultMode,0.3,false);
    struct pollfd f={0,POLLIN,0}; char z[16]; if(poll(&f,1,0)>0&&read(0,z,sizeof z)<=0)return 0; }}
