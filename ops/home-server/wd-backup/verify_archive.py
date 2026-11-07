import hashlib,json,os,stat,subprocess,sys,time
base='/srv/home-storage/archive'
manifest='/var/lib/home-storage-migration/wd-archive-sha256.jsonl'
expected='237acf70-f474-4a5e-af5e-da1e7bf9fed6'
def check_mount():
    targets=subprocess.check_output(['findmnt','-n','-o','TARGET','-M','/srv/home-storage'],text=True).splitlines()
    uuid=subprocess.check_output(['findmnt','-n','-o','UUID','-M','/srv/home-storage'],text=True).strip()
    if targets != ['/srv/home-storage'] or uuid != expected: raise RuntimeError('expected WD filesystem not mounted')
count=0; checked=0; started=time.monotonic()
print('Starting post-expansion archive verification',flush=True)
check_mount()
with open(manifest,encoding='utf-8') as stream:
 for line in stream:
  row=json.loads(line); rel=row['path']; path=os.path.join(base,rel)
  if os.path.commonpath([base,os.path.abspath(path)]) != base: raise RuntimeError('invalid manifest path')
  s=os.lstat(path)
  if stat.S_IFMT(s.st_mode)!=row['mode']: raise RuntimeError('type mismatch: '+repr(rel))
  if stat.S_ISREG(s.st_mode):
   if s.st_size!=row['size']: raise RuntimeError('size mismatch: '+repr(rel))
   h=hashlib.sha256()
   with open(path,'rb') as f:
    while chunk:=f.read(4*1024*1024): h.update(chunk)
   if h.hexdigest()!=row['sha256']: raise RuntimeError('SHA-256 mismatch: '+repr(rel))
   count+=1; checked+=s.st_size
   if count%500==0:
    check_mount(); print('Verified',count,'files;',checked,'bytes; elapsed',round(time.monotonic()-started),'seconds',flush=True)
  elif stat.S_ISLNK(s.st_mode):
   if os.readlink(path)!=row['target']: raise RuntimeError('link mismatch: '+repr(rel))
  elif not stat.S_ISDIR(s.st_mode): raise RuntimeError('unexpected type: '+repr(rel))
check_mount()
if count!=30339 or checked!=826312697581: raise RuntimeError('unexpected inventory totals')
print('SHA-256 verification PASSED:',count,'regular files;',checked,'bytes; elapsed',round(time.monotonic()-started),'seconds',flush=True)
