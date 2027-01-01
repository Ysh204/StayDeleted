"""Download exact upstream Windows packages. No npm lifecycle scripts or global installs."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
from urllib.request import Request, urlopen
import zipfile

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / "versions.json").read_text(encoding="utf-8"))


def metadata(url):
    with urlopen(Request(url,headers={"User-Agent":"Windows-CLI-compatibility-check"}), timeout=60) as res:
        return json.load(res)


def latest(name):
    """Resolve a stable CLI release, keeping the expected executable path."""
    item = dict(PINS[name])
    if name in ("cline","kilo"):
        parent = "cline" if name=="cline" else "@kilocode/cli"
        package = "@cline/cli-windows-x64" if name=="cline" else "@kilocode/cli-windows-x64"
        reg = "https://registry.npmjs.org/"
        version = metadata(reg + parent + "/latest")["version"]
        dist = metadata(reg + package + "/" + version)["dist"]
        url, digest = dist["tarball"], dist["integrity"]
        if not url.startswith(reg + package + "/-/"):
            raise ValueError("Unexpected package source")
    else:
        repo = "aaif-goose/goose" if name=="goose" else "anomalyco/opencode"
        info = metadata("https://api.github.com/repos/"+repo+"/releases/latest")
        version = info["tag_name"].removeprefix("v")
        asset = next(x for x in info["assets"] if x["name"]==item["url"].split("/")[-1])
        url, digest = asset["browser_download_url"], asset["digest"]
        if not url.startswith("https://github.com/"+repo+"/releases/download/"):
            raise ValueError("Unexpected release source")
    if not re.fullmatch(r"\d+\.\d+\.\d+",version):
        raise ValueError("Expected stable CLI version")
    item.update(version=version,url=url,digest=digest)
    return item


def install(name, dist, pin):
    target = dist / name / pin["exe"]
    print(name, pin["version"], flush=True)
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "archive"
        with urlopen(pin["url"],timeout=180) as src, path.open("wb") as out:
            shutil.copyfileobj(src, out, 256 * 1024)
        with path.open("rb") as archive:
            if pin["url"].endswith(".zip"):
                actual = "sha256:" + hashlib.file_digest(archive,"sha256").hexdigest()
            else:
                actual = "sha512-" + base64.b64encode(hashlib.file_digest(archive,"sha512").digest()).decode()
        if actual != pin["digest"]:
            raise ValueError("Wrong archive digest for " + name)
        target.parent.mkdir(parents=True, exist_ok=True)
        if pin["url"].endswith(".zip"):
            with zipfile.ZipFile(path) as pack, pack.open(pin["exe"]) as src, target.open("wb") as out:
                shutil.copyfileobj(src,out)
        else:
            with tarfile.open(path,"r:gz") as pack:
                entry = pack.getmember(pin["exe"])
                if not entry.isfile():
                    raise ValueError("Expected an executable file")
                with pack.extractfile(entry) as src, target.open("wb") as out:
                    shutil.copyfileobj(src,out)
        print("Verified and installed",name,flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--clients", nargs="+",choices=list(PINS),default=list(PINS))
    p.add_argument("--dist",type=Path,default=HERE/"dist")
    p.add_argument("--check-updates",action="store_true",
                   help="Write a proposed versions.next.json for review. Does not install.")
    args=p.parse_args()
    with ThreadPoolExecutor(4) as pool:
        if args.check_updates:
            proposed = PINS.copy()
            for name, version in zip(args.clients, pool.map(latest,args.clients)):
                proposed[name] = version
                print(name, PINS[name]["version"], "->", version["version"])
            (HERE/"versions.next.json").write_text(json.dumps(proposed,indent=2)+"\n",encoding="utf-8")
        else:
            list(pool.map(lambda name:install(name,args.dist,PINS[name]),args.clients))
