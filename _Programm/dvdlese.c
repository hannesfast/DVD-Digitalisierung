// dvdlese: liest Sektoren einer nicht eingehängten DVD per SCSI READ(12) mit Streaming-Bit. Das Laufwerk versucht
// eine zerkratzte Stelle dann nur kurz (gemessen: höchstens ca. 9 s statt ca. 2 min über /dev/rdiskN).
// Eingabe je Zeile: <LBA> <Anzahl>. Antwort: 4 Byte Zahl der gelesenen Sektoren (little endian), dann diese Sektoren.
// Beim Start kommt eine 4-Byte-Null, sobald das Laufwerk bereit ist. Ende mit dem Schließen der Eingabe.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/IOCFPlugIn.h>
#include <IOKit/scsi/SCSITaskLib.h>
static SCSITaskDeviceInterface **dev; static uint32_t tmo=15000; static int unbekannt;
static int run(uint8_t*cdb,int n,void*buf,uint32_t len,int dir,UInt64*done){
  SCSITaskInterface**t=(*dev)->CreateSCSITask(dev); if(!t)return -1; IOVirtualRange r={(IOVirtualAddress)buf,len};
  SCSI_Sense_Data s; memset(&s,0,sizeof s); SCSITaskStatus st=0; UInt64 d=0;
  (*t)->SetCommandDescriptorBlock(t,cdb,n); if(len)(*t)->SetScatterGatherEntries(t,&r,1,len,dir);
  (*t)->SetTimeoutDuration(t,tmo); IOReturn kr=(*t)->ExecuteTaskSync(t,&s,&st,&d);
  (*t)->Release(t); if(done)*done=d;
  if(kr==kIOReturnNoDevice||kr==kIOReturnNotAttached||kr==kIOReturnNotOpen||kr==kIOReturnOffline||(st==2&&(s.SENSE_KEY&0xf)==2&&s.ADDITIONAL_SENSE_CODE==0x3A))
    exit(5);                               // Laufwerk abgezogen oder Disc entfernt
  // Befehl oder Streaming-Bit unbekannt: nicht jedes Laufwerk kennt READ(12) mit diesem Bit
  unbekannt=st==2&&(s.SENSE_KEY&0xf)==5&&(s.ADDITIONAL_SENSE_CODE==0x20||s.ADDITIONAL_SENSE_CODE==0x24);
  return (kr||st)?-1:0;}
static void be32(uint8_t*p,uint32_t v){p[0]=v>>24;p[1]=v>>16;p[2]=v>>8;p[3]=v;}
static void raus(const void*p,size_t n){ if(fwrite(p,1,n,stdout)!=n)exit(4); }
int main(void){
  CFMutableDictionaryRef m=CFDictionaryCreateMutable(NULL,0,&kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks),p=CFDictionaryCreateMutable(NULL,0,&kCFTypeDictionaryKeyCallBacks,&kCFTypeDictionaryValueCallBacks);
  CFDictionarySetValue(p,CFSTR(kIOPropertySCSITaskDeviceCategory),CFSTR(kIOPropertySCSITaskAuthoringDevice)); CFDictionarySetValue(m,CFSTR(kIOPropertyMatchKey),p);
  io_service_t svc=IOServiceGetMatchingService(kIOMainPortDefault,m); if(!svc){fprintf(stderr,"kein Laufwerk\n");return 1;}
  IOCFPlugInInterface**pl;SInt32 sc; IOReturn k0=1;
  for(int i=0;i<20&&k0;i++){ if(i)usleep(500000); k0=IOCreatePlugInInterfaceForService(svc,kIOMMCDeviceUserClientTypeID,kIOCFPlugInInterfaceID,&pl,&sc); }  // klappt nicht immer sofort
  if(k0){fprintf(stderr,"kein Zugriff auf das Laufwerk (0x%x)\n",k0);return 1;}
  MMCDeviceInterface**mmc;(*pl)->QueryInterface(pl,CFUUIDGetUUIDBytes(kIOMMCDeviceInterfaceID),(LPVOID)&mmc); dev=(*mmc)->GetSCSITaskDeviceInterface(mmc);
  IOReturn kr=0; for(int i=0;i<15;i++){ if(!(kr=(*dev)->ObtainExclusiveAccess(dev)))break; sleep(2);}
  if(kr){fprintf(stderr,"Laufwerk belegt (0x%x)\n",kr);return 2;}
  uint8_t mp[64]={0},ms[10]={0x5A,0x08,0x01,0,0,0,0,0,64,0};          // Seite 01: keine eigenen Wiederholungen
  if(!run(ms,10,mp,64,kSCSIDataTransfer_FromTargetToInitiator,NULL)&&mp[9]<=40){
    int l=mp[9]+10; mp[0]=mp[1]=0; mp[8]&=0x3f; mp[11]=0; uint8_t sl[10]={0x55,0x10,0,0,0,0,0,0,l,0};
    run(sl,10,mp,l,kSCSIDataTransfer_FromInitiatorToTarget,NULL);}
  uint32_t null=0,l,n; raus(&null,4); fflush(stdout);
  static uint8_t buf[256*2048]; char z[64]; int einfach=0;           // einfach: normales READ(10), falls nötig
  while(fgets(z,sizeof z,stdin)){
    if(sscanf(z,"%u %u",&l,&n)!=2||n<1||n>256)break;
    uint8_t c[12]={0xA8,0,0,0,0,0,0,0,0,0,0x80,0}; be32(c+2,l); be32(c+6,n); UInt64 d=0;
    uint32_t ok=0;
    if(!einfach){ ok=run(c,12,buf,n*2048,kSCSIDataTransfer_FromTargetToInitiator,&d)?0:(uint32_t)(d/2048); if(!ok&&unbekannt)einfach=1; }
    if(einfach){ uint8_t e[10]={0x28,0,0,0,0,0,0,(uint8_t)(n>>8),(uint8_t)n,0}; be32(e+2,l); d=0;
      ok=run(e,10,buf,n*2048,kSCSIDataTransfer_FromTargetToInitiator,&d)?0:(uint32_t)(d/2048); }
    raus(&ok,4); raus(buf,ok*2048); fflush(stdout);
  }
  (*dev)->ReleaseExclusiveAccess(dev); return 0;}
