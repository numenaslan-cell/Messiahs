# minimal ISO9660 (Joliet-less) writer: files in root dir, volume id CIDATA
# 以 python3 產生 cloud-init NoCloud 種子 ISO（volume id CIDATA），不需要 genisoimage/xorriso
import sys, struct, os
out, vol = sys.argv[1], sys.argv[2]
files = [(os.path.basename(p), open(p,'rb').read()) for p in sys.argv[3:]]
S=2048
def both16(n): return struct.pack('<H',n)+struct.pack('>H',n)
def both32(n): return struct.pack('<I',n)+struct.pack('>I',n)
def drec(lba, size, name, isdir, root=False):
    if root: ident=b'\x00'
    elif isdir: ident=name
    else: ident=name
    ln=33+len(ident)
    if ln%2: ln+=1
    r=struct.pack('<BB',ln,0)+both32(lba)+both32(size)+bytes([126,12,15,0,0,0,0,2 if isdir else 0,0,0])+both16(1)+bytes([len(ident)])+ident
    return r.ljust(ln,b'\x00')
# layout: 16 sys, 17 PVD, 18 terminator, 19 L path table LE, 20 path table BE, 21 root dir, 22+ files
root_lba=20
lba=21
placed=[]
for n,d in files:
    placed.append((n,d,lba)); lba+=(len(d)+S-1)//S
rootdir=drec(root_lba,S,b'',True,True)+drec(root_lba,S,b'\x01',True)
for n,d,l in placed:
    rootdir+=drec(l,len(d),n.upper().encode()+b';1',False)
assert len(rootdir)<=S
rootdir=rootdir.ljust(S,b'\x00')
def pvd():
    p=bytearray(S)
    p[0]=1; p[1:6]=b'CD001'; p[6]=1
    p[8:40]=b' '*32
    p[40:72]=vol.encode().ljust(32)
    p[80:88]=both32(lba)
    p[120:124]=both16(1); p[124:128]=both16(1); p[128:132]=both16(S)
    p[132:140]=both32(10)
    p[140:144]=struct.pack('<I',19); p[148:152]=struct.pack('>I',20)
    p[156:190]=drec(root_lba,S,b'',True,True)
    for a,b in ((190,318),(318,446),(446,574),(574,702)):
        p[a:b]=b' '* (b-a)
    p[813]=1
    return bytes(p)
pt_le=struct.pack('<BBIHB',1,0,root_lba,1,0)+b'\x00'
pt_be=struct.pack('>BBIHB',1,0,root_lba,1,0)+b'\x00'
img=b'\x00'*(16*S)+pvd()+(bytes([255])+b'CD001'+bytes([1])).ljust(S,b'\x00')
img+=pt_le.ljust(S,b'\x00')+pt_be.ljust(S,b'\x00')+rootdir
for n,d,l in placed:
    img+=d.ljust(((len(d)+S-1)//S)*S,b'\x00')
open(out,'wb').write(img)
