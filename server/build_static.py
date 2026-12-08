"""Build static/index.html from the Apps Script dashboard (apps-script/Index.html) so both share one UI."""
import os, re
here = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(here, "..", "apps-script", "Index.html"), encoding="utf-8").read()
src = src.replace("var KEY=<?!= JSON.stringify(key) ?>", "var KEY=new URLSearchParams(location.search).get('k')||''")
new_run = ("function run(fn){var a=[].slice.call(arguments,1);return fetch('api/'+fn+'?k='+encodeURIComponent(KEY),{method:'POST',headers:{'Content-Type':'application/json'},"
           "body:JSON.stringify({args:a})}).then(function(r){return r.json()}).then(function(j){if(!j.ok)throw new Error(j.error||'error');return j.data})}")
src, n = re.subn(r"function run\(fn\)\{.*?\}\n", lambda m: new_run + "\n", src, count=1, flags=re.S)
assert n == 1 and "google.script" not in src, "run() replacement failed"
os.makedirs(os.path.join(here, "static"), exist_ok=True)
open(os.path.join(here, "static", "index.html"), "w", encoding="utf-8").write(src)
print("built static/index.html")
