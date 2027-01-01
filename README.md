# Which coding CLIs work behind a company proxy?

**Windows x64 · 1 January 2027 · Custom model endpoints**

All four command-line clients completed a model request through the simulated company proxy when given the test certificate authority. All four rejected a certificate from a different authority. Two full runs on the same Windows machine produced the same 12 results.

| CLI release | Direct model call | Proxy with trusted CA | Untrusted certificate rejected |
| --- | :---: | :---: | :---: |
| [Cline 3.0.77](https://github.com/cline/cline/releases/tag/cli-v3.0.77) | Pass | Pass | Pass |
| [OpenCode 2.7.0](https://github.com/anomalyco/opencode/releases/tag/v2.7.0) | Pass | Pass | Pass |
| [Goose 1.64.0](https://github.com/aaif-goose/goose/releases/tag/v1.64.0) | Pass | Pass | Pass |
| [Kilo Code 7.11.3](https://github.com/Kilo-Org/kilocode/releases/tag/v7.11.3) | Pass | Pass | Pass |

**The setting that mattered most** was [Goose’s `GOOSE_CA_CERT_PATH`](https://github.com/aaif-goose/goose/blob/v1.64.0/crates/goose/src/config/tls.rs). Set it to the approved CA bundle for the process. The harness also passes `NODE_EXTRA_CA_CERTS` and `SSL_CERT_FILE`. These are configured results. They do not measure default behavior on a managed laptop.

The scope is one text reply from a synthetic OpenAI-compatible service. Built-in sign-in, official model services, IDEs, updates, browser tools, streaming over long connections, authenticated proxies, OS trust-store integration and real corporate gateways remain untested. There is no overall winner or security certification.

## Run it locally

Use a disposable Windows x64 environment with Python 3.14. No paid model account, Docker, administrator access or global certificate installation is required. The installer downloads four large official packages. Allow about 2 GB of free space. Clients may make unrelated startup or metadata requests. This is a local fixture, not an outbound firewall.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe bench.py --selftest
.\.venv\Scripts\python.exe install.py
.\.venv\Scripts\python.exe bench.py --jobs 4
```

To select just one client, add `--clients goose` to both the installer and benchmark commands. The default is one client at a time. The published run used four workers, with each client's three cases in sequence.

[versions.json](versions.json) records the upstream packages, checksums and exact versions. [install.py](install.py) verifies archive digests and extracts the CLI executables only. To check for new versions, run `python install.py --check-updates` in the virtual environment. Compare `versions.next.json` with the committed pins. Review the source, version and digest changes before replacing the pins and repeating both steps.

## What the checks observe

1. **Direct** — The packaged CLI sends a chat completion to a loopback HTTP endpoint. The server checks for the test prompt and returns a random receipt generated separately for the case. Passing requires a full reply, that receipt in client output and a successful exit.
2. **Trusted proxy** — The model URL becomes `https://model.invalid/v1`. Only the local fixture can serve this reserved name. It accepts HTTP CONNECT for that one destination on port 443, terminates TLS locally with a certificate signed by the test CA, and implements the same chat service. No traffic is forwarded. Passing requires the same successful receipt.
3. **Untrusted certificate** — The fixture presents a certificate for the same hostname issued by a different CA. The configured trust file stays the same. Passing requires a successful trusted case, an observed CONNECT, a certificate error or certificate alert, and no successful TLS session or model request. A timeout alone is inconclusive.

[fixture.py](fixture.py) creates temporary certificates for each client. The Python reference client checks the three scenarios before the CLIs run. [bench.py](bench.py) uses fresh temporary homes, an empty working directory per case and a synthetic API key. No real prompt history, keys or traffic captures are required. The CLI version is checked before any scores are recorded.

## Exact client settings

Each client uses model ID `gpt-4o` as a label for the local fixture. Direct requests use a dynamic loopback port. The two proxy cases set `HTTP_PROXY` and `HTTPS_PROXY` to the fixture's loopback address. `NO_PROXY` lists only `localhost,127.0.0.1,::1`. The process receives `NODE_USE_ENV_PROXY=1`.

| Client | Model configuration |
| --- | --- |
| Cline | `cline auth --provider openai` with a temporary config and custom base URL. One JSON prompt in an empty temporary trusted directory with tool auto-approval off. |
| OpenCode and Kilo | Temporary JSON config with `@ai-sdk/openai-compatible`, provider `fixture` and the explicit model endpoint. The command selects `fixture/gpt-4o`. |
| Goose | `GOOSE_PROVIDER=openai`, `OPENAI_HOST` set to the model origin, `GOOSE_CA_CERT_PATH` set to the test root, no profile or session. |

The model fixture answers only the connectivity prompt. A new run creates different ports, receipts and test certificates. The assertions stay the same.

## Reading and sharing results

The JSON output defaults to `results.json` and is ignored by Git. It contains event names, receipt checks, exit statuses and verdicts. `SETUP` means configuration failed. `INCONCLUSIVE` means evidence was insufficient. `REVIEW` means investigate the case before drawing a conclusion. A non-passing cell exits the benchmark with a nonzero status.

Keep new failures private while reproducing them. Rule out fixture or configuration errors and contact the project maintainers before publishing a negative result. Never share debug logs without reviewing them for sensitive details.

This comparison produced a tie. There is no automatic schedule. A useful future scenario should come from a reproducible user report.
