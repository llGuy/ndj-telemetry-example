# ndj-telemetry-example

Reference integration for the Incandor telemetry SDK.

- **[INTEGRATION.md](INTEGRATION.md)** — protocol and integration steps.
- **[forwarder.py](forwarder.py)** — working stateless backend in ~150 lines of Python.
- **[commerce.html](commerce.html)** — example page that loads the SDK.

## Run it

```bash
pip install cryptography

NDJ_TEST_PK=pk_xxx \
NDJ_TEST_SK=sk_xxx \
NDJ_UPSTREAM=https://api.incandor.com \
python3 forwarder.py
```

Then open `http://127.0.0.1:9000` in a browser. The forwarder serves `commerce.html` at `/` and proxies the four SDK routes upstream.
