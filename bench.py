"""Windows x64 proxy compatibility check, with a fresh profile per cell."""
import argparse
import concurrent.futures
import ctypes
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
import time

from fixture import HOST, MODEL, PROMPT, make_chain, serve

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / "versions.json").read_text(encoding="utf-8"))
CASES = ("direct", "proxy", "untrusted")
KEY = "fake-key-for-model-fixture-only"


def settings(client, exe, folder, server, root):
    # Inherit only the Windows environment necessary to locate system programs.
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "OS",
        "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "PROGRAMFILES", "PROGRAMFILES(X86)"}}
    env["PATH"] = os.pathsep.join([str(exe.parent), os.path.join(env["SYSTEMROOT"],"System32"),
                                  env["SYSTEMROOT"]])
    for k, path in {"USERPROFILE":".","HOME":".","APPDATA":"roaming","LOCALAPPDATA":"local",
                    "TEMP":"tmp","TMP":"tmp","XDG_CONFIG_HOME":"config","XDG_CACHE_HOME":"cache",
                    "XDG_STATE_HOME":"state","XDG_DATA_HOME":"data"}.items():
        (folder / path).mkdir(parents=True,exist_ok=True)
        env[k] = str(folder / path)
    env.update(CI="1", NO_COLOR="1", TERM="dumb", DO_NOT_TRACK="1",
               NODE_EXTRA_CA_CERTS=str(root), SSL_CERT_FILE=str(root),
               NO_PROXY="localhost,127.0.0.1,::1", NODE_USE_ENV_PROXY="1")
    if not server.direct:
        env.update(HTTPS_PROXY=server.address, HTTP_PROXY=server.address)
    api = server.base + "/v1"
    if client == "goose":
        env.update(GOOSE_PATH_ROOT=str(folder / "goose"), GOOSE_DISABLE_KEYRING="1",
                   GOOSE_TELEMETRY_ENABLED="false", GOOSE_MODE="chat", OPENAI_HOST=server.base,
                   GOOSE_CA_CERT_PATH=str(root),
                   OPENAI_API_KEY=KEY, GOOSE_PROVIDER="openai", GOOSE_MODEL=MODEL)
        return env, [], [str(exe),"run","--no-session","--no-profile","--text",PROMPT]
    if client == "cline":
        env["CLINE_TRUST_WORKSPACE"] = "1"  # only the new, empty temporary directory
        conf = ["--config", str(folder / "cline")]
        auth = [str(exe), "auth", "--provider", "openai", "--apikey", KEY, "--modelid", MODEL,
                "--baseurl", api, *conf]
        return env, auth, [str(exe), *conf, "--json","--auto-approve","false","--retries","1",PROMPT]
    if client not in ("kilo", "opencode"):
        raise ValueError(client)
    config = {"autoupdate":False, "enabled_providers":["fixture"], "model":"fixture/"+MODEL,
              "provider":{"fixture":{"npm":"@ai-sdk/openai-compatible","name":"Test",
                          "options":{"baseURL":api,"apiKey":KEY},
                          "models":{MODEL:{"name":"Test model"}}}}}
    f = folder / (client + ".json")
    f.write_text(json.dumps(config),encoding="utf-8")
    for prefix in ("OPENCODE","KILO"):
        for k,v in {"CONFIG":str(f),"DISABLE_AUTOUPDATE":"1","DISABLE_MODELS_FETCH":"1",
                    "DISABLE_DEFAULT_PLUGINS":"1","DISABLE_CLAUDE_CODE":"1",
                    "DISABLE_PROJECT_CONFIG":"1","DISABLE_LSP_DOWNLOAD":"1"}.items():
            env[prefix+"_"+k] = v
    return env, [], [str(exe),"run","--format","json","-m","fixture/"+MODEL,PROMPT]


def invoke(cmd, env, wd, timeout):
    # Contain only this invocation. Some clients leave background helpers running.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = ctypes.c_void_p
    kernel.CreateJobObjectW.argtypes = [handle, ctypes.c_wchar_p]
    kernel.CreateJobObjectW.restype = handle
    kernel.AssignProcessToJobObject.argtypes = [handle, handle]
    kernel.TerminateJobObject.argtypes = [handle, ctypes.c_uint]
    kernel.CloseHandle.argtypes = [handle]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        p = subprocess.Popen(cmd,cwd=wd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
        if not kernel.AssignProcessToJobObject(job, int(p._handle)):
            error = ctypes.get_last_error()
            p.kill()
            p.communicate()
            raise ctypes.WinError(error)
        try:
            output = p.communicate(timeout=timeout)[0]
            rc = p.returncode
        except subprocess.TimeoutExpired:
            kernel.TerminateJobObject(job, 1)
            output = p.communicate(timeout=8)[0]
            rc = "timeout"
    finally:
        kernel.TerminateJobObject(job, 0)
        kernel.CloseHandle(job)
    return rc, output.decode("utf-8","replace")


def cell(client, exe, folder, server, ca, args):
    wd = folder / "empty"
    wd.mkdir()
    env, auth, cmd = settings(client,exe,folder,server,ca)
    if auth:
        rc,out = invoke(auth,env,wd,args.timeout)
        if args.debug:
            print("setup",client,out[-700:])
        if rc != 0:
            return {"status":"SETUP","exit":rc,"events":[]}
    rc, out = invoke(cmd,env,wd,args.timeout)
    if args.debug:
        print(client, out[-1200:])
    time.sleep(0.1)
    events = server.events[:]
    receipt = server.receipt in out
    cert_error = bool(re.search(r"unknown issuer|self.signed|unknown ca|unable to (get local issuer|verify)"
                                r"|certificate (verify|validation|chain|error)|untrustedroot"
                                r"|cert_authority_invalid|CERT_UNTRUSTED|invalid peer certificate"
                                r"|UnknownIssuer|CERTIFICATE_VERIFY_FAILED",out,re.I))
    alert = any(e.startswith("tls:") and ("UNKNOWN_CA" in e or "CERTIFICATE" in e) for e in events)
    return dict(exit=rc,events=events,receipt=receipt,cert_error=cert_error or alert)


def classify(case, row, prior):
    if row.get("status"):
        return row["status"]
    events = row["events"]
    if case == "untrusted":
        if "chat" in events or row["receipt"]:
            return "REVIEW"
        if ("connect" in events and "tls_ok" not in events and row["cert_error"]
                and row["exit"] != "timeout"):
            return "PASS" if prior.get("proxy")=="PASS" else "INCONCLUSIVE"
        return "INCONCLUSIVE"
    if "replied" in events and row["receipt"] and row["exit"]==0:
        return "PASS"
    if case == "proxy" and prior.get("direct")=="PASS":
        return "REVIEW"
    return "INCONCLUSIVE"


def run_one(name, args):
    pin = PINS[name]
    exe = (args.dist / name / pin["exe"]).resolve()
    if not exe.is_file():
        raise FileNotFoundError(exe)
    result = {"client":name, "version":pin["version"], "tests":{}}
    with tempfile.TemporaryDirectory(prefix="model-case-",ignore_cleanup_errors=True) as td:
        path = Path(td)
        root, authorized = make_chain(path,"allowed")
        _, other = make_chain(path,"other")
        with serve(True, authorized) as server:
            check = path / "version"
            check.mkdir()
            env, _, _ = settings(name, exe, check, server, root)
            rc, banner = invoke([str(exe),"--version"],env,check,args.timeout)
            if rc != 0 or not re.search(r"(?<![\d.])"+re.escape(pin["version"])+r"(?![\d.\-])",banner):
                raise ValueError("Unexpected installed version of " + name)
        prior = {}
        for case in CASES:
            folder = path / case
            folder.mkdir()
            with serve(case=="direct",other if case=="untrusted" else authorized) as server:
                row = cell(name,exe,folder,server,root,args)
            prior[case] = row["status"] = classify(case,row,prior)
            result["tests"][case] = row
            print(name,case,json.dumps(row),flush=True)
    return result


def selftest():
    with tempfile.TemporaryDirectory() as td:
        root, allowed = make_chain(Path(td),"allowed")
        _, other = make_chain(Path(td),"other")
        for case in CASES:
            with serve(case=="direct", other if case=="untrusted" else allowed) as server:
                if server.direct:
                    conn = http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                else:
                    conn = http.client.HTTPSConnection("127.0.0.1",server.server_port,
                        context=ssl.create_default_context(cafile=str(root)),timeout=5)
                    conn.set_tunnel(HOST,443)
                try:
                    conn.request("POST","/v1/chat/completions",json.dumps({"messages":[
                        {"role":"user","content":PROMPT}],"stream":True}))
                    body = conn.getresponse().read().decode()
                    assert case != "untrusted" and server.receipt in body and "[DONE]" in body
                except ssl.SSLCertVerificationError:
                    assert case=="untrusted" and "chat" not in server.events
                finally:
                    conn.close()
            print("reference",case,server.events,flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--clients", nargs="+", choices=list(PINS),default=list(PINS))
    parser.add_argument("--timeout",type=int,default=90)
    parser.add_argument("--dist",type=Path,default=HERE/"dist")
    parser.add_argument("--out",type=Path,default=HERE/"results.json")
    parser.add_argument("--jobs",type=int,default=1)
    parser.add_argument("--debug",action="store_true")
    parser.add_argument("--selftest",action="store_true")
    args = parser.parse_args()
    selftest()
    if args.selftest:
        sys.exit(0)
    if os.name != "nt":
        sys.exit("Client tests require Windows x64.")
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(lambda name:run_one(name,args),args.clients))
    args.out.write_text(json.dumps(results,indent=2)+"\n",encoding="utf-8")
    if any(t["status"] != "PASS" for r in results for t in r["tests"].values()):
        sys.exit(1)
