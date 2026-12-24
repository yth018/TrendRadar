from getpass import getpass
from pathlib import Path
import os,requests
os.umask(0o077)
token=getpass("GitHub fine-grained token: ").strip()
if not token.startswith("github_pat_"):
    raise SystemExit("需要 fine-grained token")
url="https://api.github.com/repos/yth018/TrendRadar/actions/artifacts?name=trendradar-state&per_page=1"
r=requests.get(url,headers={"Authorization":"Bearer "+token},timeout=15,allow_redirects=False)
if r.status_code!=200:
    raise SystemExit(f"GitHub HTTP {r.status_code}")
path=Path("/srv/trendradar/private/scheduler-token")
tmp=path.with_suffix(".new")
tmp.write_text(token)
tmp.replace(path)
print("Saved. Read check passed.")
