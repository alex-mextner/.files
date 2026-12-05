#!/usr/bin/env python3
"""Exact reviewed backup deletion with no-follow descriptors and Ubuntu byte acknowledgement."""
from __future__ import annotations
import os,sys,json,stat,tarfile,logging,datetime,atexit,hashlib,uuid
from pathlib import Path
os.umask(0o077)
if os.uname().nodename!='odroidn2':raise RuntimeError('Host mismatch')
L=Path('/tmp/odroid-backup-cleanup-20261205');L.mkdir(mode=0o700,exist_ok=True)
if L.is_symlink() or stat.S_IMODE(L.stat().st_mode)!=0o700 or L.stat().st_uid!=os.getuid():raise RuntimeError('Private log directory mismatch')
stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+str(os.getpid())+'-'+uuid.uuid4().hex[:12];log=L/('remove-batch-'+stamp+'.log');logging.basicConfig(level=logging.INFO,format='%(asctime)s %(message)s',handlers=[logging.FileHandler(log),logging.StreamHandler()]);logging.info('start log=%s',log);atexit.register(lambda:logging.info('complete log=%s',log));sys.excepthook=lambda t,v,tb:logging.error('failure %s %s',t.__name__,str(v)[:1200])
request=json.loads(sys.stdin.buffer.readline());raw=request['plan_text'].encode();plan=json.loads(raw);mode=request['mode'];plan_sha=hashlib.sha256(raw).hexdigest();roots=plan['roots']
if plan_sha!=request['plan_sha256'] or mode not in ['preflight','verify','execute']:raise RuntimeError('Exact plan/mode mismatch')
if not roots or len({r['path'] for r in roots})!=len(roots):raise RuntimeError('Empty or duplicate root plan')
for r in roots:
 p=Path(r['path'])
 if not str(p).startswith(('/mnt/wd500/home-offload/','/mnt/wd500/mac-backups/')) or '..' in p.parts:raise RuntimeError('Outside known backup roots')
 if any(p!=Path(other['path']) and p.is_relative_to(Path(other['path'])) for other in roots):raise RuntimeError('Overlapping deletion roots')
 if r['kind']=='copied-worktree-metadata':
  if r['path']!=r['mapping_proof']['physical_gitdir'] or p.parent!=Path(r['mapping_proof']['common_dir'])/'worktrees':raise RuntimeError('Copied metadata scope is not one exact worktree registration')
 elif r['kind']=='worktree-copy':
  if not any(x['relative']=='.git' and x['kind']=='file' for x in r['files']):raise RuntimeError('Worktree Git marker not explicitly preserved')
 else:raise RuntimeError('Unsupported root type')
 if r.get('opaque_retention_required') or r.get('pruned_generated_candidates'):raise RuntimeError('This reviewed protocol version does not remove opaque or omitted/generated paths')
def ss(st):return {'device':st.st_dev,'inode':st.st_ino,'mode':stat.S_IMODE(st.st_mode),'bytes':st.st_size,'mtime_ns':st.st_mtime_ns,'ctime_ns':st.st_ctime_ns,'uid':st.st_uid,'gid':st.st_gid,'nlink':st.st_nlink,'kind':'directory' if stat.S_ISDIR(st.st_mode) else 'file' if stat.S_ISREG(st.st_mode) else 'symlink' if stat.S_ISLNK(st.st_mode) else 'special'}

def chain(p):
 for q in [*reversed(p.parents),p]:
  st=q.lstat()
  if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):raise RuntimeError('Nonphysical ancestor '+str(q))
 return ss(p.lstat())

def under(t,r):return t.startswith('/') if r=='/' else t==r or t.startswith(r.rstrip('/')+'/')

def guard_owners():
 hits=[];unreadable=set();unreadable_maps=set();seen=0
 for pid in Path('/proc').iterdir():
  if not pid.name.isdigit() or int(pid.name)==os.getpid():continue
  seen+=1
  for q in [pid/'cwd',pid/'root',pid/'exe']:
   try:target=os.readlink(q)
   except FileNotFoundError:continue
   except PermissionError:unreadable.add(pid.name);continue
   if any(under(target,r['path']) for r in roots):hits.append({'pid':int(pid.name),'handle':q.name,'target':target})
  try:
   maps=(pid/'maps').read_text()
  except FileNotFoundError:maps=''
  except PermissionError:unreadable_maps.add(pid.name);maps=''
  for line in maps.splitlines():
   fields=line.split(maxsplit=5)
   if len(fields)!=6:continue
   target=fields[5].removesuffix(' (deleted)').replace('\\040',' ').replace('\\011','\t').replace('\\134','\\')
   if any(under(target,r['path']) for r in roots):hits.append({'pid':int(pid.name),'handle':'maps','target':target,'permissions':fields[1]})
  try:fds=list((pid/'fd').iterdir())
  except FileNotFoundError:continue
  except PermissionError:unreadable.add(pid.name);continue
  for q in fds:
   try:target=os.readlink(q)
   except (FileNotFoundError,PermissionError):continue
   if any(under(target.removesuffix(' (deleted)'),r['path']) for r in roots):hits.append({'pid':int(pid.name),'handle':'fd/'+q.name,'target':target})
 if hits:raise RuntimeError('Live process owns source paths: '+json.dumps(hits))
 return {'observed_processes':seen,'target_owners':hits,'unreadable_process_ids':sorted(unreadable,key=int),'unreadable_maps_process_ids':sorted(unreadable_maps,key=int)}

def mount_guard():
 text=Path('/proc/self/mountinfo').read_text();relevant=[];mounts=[];source_subtrees=[]
 def decode(v):return v.replace('\\040',' ').replace('\\011','\t').replace('\\134','\\')
 for l in text.splitlines():
  parts=l.split();m={'id':parts[0],'device':parts[2],'root':decode(parts[3]),'point':decode(parts[4]),'line':l};mounts.append(m)
  if any(under(m['point'],r['path']) for r in roots):raise RuntimeError('Mount at/below source '+m['point'])
  if m['point'] in ['/','/mnt','/mnt/wd500']:relevant.append(l)
 for r in roots:
  covering=[m for m in mounts if under(r['path'],m['point'])]
  if not covering:raise RuntimeError('No covering mount for source')
  base=max(covering,key=lambda m:len(m['point']))
  device=str(os.major(r['signature']['device']))+':'+str(os.minor(r['signature']['device']))
  if base['device']!=device:raise RuntimeError('Covering mount device mismatch')
  fs_path=str(Path(base['root'])/Path(r['path']).relative_to(base['point']));source_subtrees.append({'path':r['path'],'filesystem_path':fs_path,'device':device,'covering_mount_id':base['id']})
  for m in mounts:
   if m['id']==base['id'] or m['device']!=device:continue
   if under(fs_path,m['root']) or under(m['root'],fs_path):raise RuntimeError('Another mount exposes source filesystem subtree: '+m['point']+' root='+m['root'])
 return {'mountinfo':text,'covering_mount_lines':relevant,'source_filesystem_subtrees':source_subtrees}

def open_dirs(path):
 p=Path(path)
 if not p.is_absolute() or '..' in p.parts:raise RuntimeError('Unsafe directory path')
 fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
 try:
  for part in p.parts[1:]:
   nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=nxt
  return fd
 except BaseException:os.close(fd);raise

def entry_parent(rootfd,relative):
 parts=Path(relative).parts
 if not parts or Path(relative).is_absolute() or '..' in parts:raise RuntimeError('Unsafe relative path')
 fd=os.dup(rootfd)
 try:
  for part in parts[:-1]:
   nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=nxt
  return fd,parts[-1]
 except BaseException:os.close(fd);raise

FILE_KEYS=('device','inode','mode','bytes','mtime_ns','ctime_ns','uid','gid','nlink')
DIR_KEYS=('device','inode','mode','mtime_ns','ctime_ns','uid','gid')
def eq(now,expected,keys):return all(k not in expected or now[k]==expected[k] for k in keys)
def validate(r):
 rootfd=open_dirs(r['path']);expected={x['relative']:x for x in r['files']};dirs={x['relative']:x for x in r['directories']};seen=set();seen_dirs=set()
 try:
  sig=ss(os.fstat(rootfd))
  if sig['device']!=2081 or not eq(sig,r['signature'],DIR_KEYS):raise RuntimeError('Root identity changed '+r['path'])
  def walk(fd,prefix=''):
   for name in os.listdir(fd):
    rel=prefix+name;now=ss(os.stat(name,dir_fd=fd,follow_symlinks=False))
    if now['kind']=='directory':
     d=dirs.get(rel)
     if d is None or not eq(now,d,DIR_KEYS):raise RuntimeError('Unexpected/changed directory '+r['path']+'/'+rel)
     seen_dirs.add(rel);child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
     try:
      if not eq(ss(os.fstat(child)),d,DIR_KEYS):raise RuntimeError('Directory changed during opening')
      walk(child,rel+'/')
     finally:os.close(child)
    else:
     x=expected.get(rel)
     if x is None or now['kind']!=x['kind'] or not eq(now,x,FILE_KEYS):raise RuntimeError('Unexpected/changed file '+r['path']+'/'+rel)
     if now['kind']=='symlink' and os.readlink(name,dir_fd=fd)!=x['target']:raise RuntimeError('Symlink target changed')
     if now['kind'] not in ['file','symlink']:raise RuntimeError('Special entry unsupported')
     seen.add(rel)
  walk(rootfd)
  if seen!=set(expected) or seen_dirs!=set(dirs):raise RuntimeError('Complete file/directory inventory changed '+r['path'])
  return {'path':r['path'],'signature':sig,'regular_files':sum(x['kind']=='file' for x in expected.values()),'symlinks':sum(x['kind']=='symlink' for x in expected.values()),'directories':len(dirs)}
 finally:os.close(rootfd)

owners=guard_owners();mounts=mount_guard();checked=[validate(r) for r in roots]
if mode=='preflight':
 print(json.dumps({'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'plan_sha256':plan_sha,'roots':checked,'owners':owners,'mounts':mounts,'log':str(log)}));sys.exit(0)
with tarfile.open(fileobj=sys.stdout.buffer,mode='w|',format=tarfile.PAX_FORMAT) as tf:
 for r in roots:
  rootfd=open_dirs(r['path'])
  try:
   for x in r['files']:
    if x['kind']!='file':continue
    fd,name=entry_parent(rootfd,x['relative'])
    try:
     with os.fdopen(os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd),'rb') as f:
      before=ss(os.fstat(f.fileno()))
      if before['kind']!='file' or not eq(before,x,FILE_KEYS):raise RuntimeError('Changed file before readback')
      m=tarfile.TarInfo(x['verification_key']);m.size=x['bytes'];m.mode=x['mode'];tf.addfile(m,f)
      if before!=ss(os.fstat(f.fileno())):raise RuntimeError('File changed during readback')
    finally:os.close(fd)
  finally:os.close(rootfd)
sys.stdout.buffer.flush();logging.info('source byte stream complete; awaiting archive+byte proof')
ack=sys.stdin.buffer.readline().decode().strip()
if ack!=(('VERIFIED_DELETE ' if mode=='execute' else 'VERIFIED_ONLY ')+plan_sha):raise RuntimeError('Required Ubuntu acknowledgement absent')
if mode=='execute' and not request.get('parent_reviewed'):raise RuntimeError('Exact parent review absent')
owners=guard_owners();mounts=mount_guard();checked=[validate(r) for r in roots]
state=Path('/home/ultra/.local/state/backup-worktree-cleanup-20261205/guarded-task-links');chain(state.parent);state.mkdir(mode=0o700,exist_ok=True)
if state.is_symlink() or state.stat().st_uid!=os.getuid() or stat.S_IMODE(state.stat().st_mode)!=0o700:raise RuntimeError('Receipt directory privacy changed')
rp=state/('batch-'+mode+'-'+stamp+'.json');receipt={'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'mode':mode,'plan_sha256':plan_sha,'archives':plan['archives'],'roots_before':checked,'owners_before':owners,'mounts_before':mounts,'removed':[],'log':str(log)}
def save():
 tmp=rp.with_suffix('.tmp');tmp.write_text(json.dumps(receipt,indent=2)+'\n');os.chmod(tmp,0o600);tmp.replace(rp)
save()
if mode=='execute':
 for r in roots:
  p=Path(r['path']);parentfd=open_dirs(p.parent);rootfd=os.open(p.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parentfd)
  try:
   if not eq(ss(os.fstat(rootfd)),r['signature'],DIR_KEYS):raise RuntimeError('Root changed immediately before removal')
   for x in r['files']:
    fd,name=entry_parent(rootfd,x['relative'])
    try:
     now=ss(os.stat(name,dir_fd=fd,follow_symlinks=False))
     if now['kind']!=x['kind'] or not eq(now,x,FILE_KEYS):raise RuntimeError('File changed immediately before unlink')
     if now['kind']=='symlink' and os.readlink(name,dir_fd=fd)!=x['target']:raise RuntimeError('Symlink changed before unlink')
     os.unlink(name,dir_fd=fd)
    finally:os.close(fd)
   for d in sorted(r['directories'],key=lambda x:len(Path(x['relative']).parts),reverse=True):
    fd,name=entry_parent(rootfd,d['relative'])
    try:
     now=ss(os.stat(name,dir_fd=fd,follow_symlinks=False))
     if now['kind']!='directory' or not eq(now,d,('device','inode','mode','uid','gid')):raise RuntimeError('Directory replaced before rmdir')
     os.rmdir(name,dir_fd=fd)
    finally:os.close(fd)
   os.close(rootfd);rootfd=None
   if not eq(ss(os.stat(p.name,dir_fd=parentfd,follow_symlinks=False)),r['signature'],('device','inode','mode','uid','gid')):raise RuntimeError('Root replaced before rmdir')
   os.rmdir(p.name,dir_fd=parentfd);os.fsync(parentfd)
  finally:
   if rootfd is not None:os.close(rootfd)
   os.close(parentfd)
  if p.exists() or p.is_symlink():raise RuntimeError('Root remains after removal')
  receipt['removed'].append({'path':str(p),'source_id':r['source_id'],'source_inode':r['signature']['inode'],'files':len(r['files']),'directories':len(r['directories']),'completed_at':datetime.datetime.now(datetime.timezone.utc).isoformat()});save();logging.info('removed path=%s files=%d',p,len(r['files']))
receipt['finished_at']=datetime.datetime.now(datetime.timezone.utc).isoformat();save();logging.info('receipt=%s removed=%d',rp,len(receipt['removed']))
