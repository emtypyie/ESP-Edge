# espedge host tool

```bash
pip install -r requirements.txt
python -m espedge run --port /dev/ttyUSB0 --out data/A            # full S0-S5 x 5 campaign on the flashed config
python -m espedge flood 192.168.1.50 --flood udp-open,udp-closed  # manual flood (icmp needs root)
python -m espedge analyze data --out results --png                # tables + PDF figures
python -m espedge simulate --out data/synthetic                   # synthetic runs for pipeline tests
pytest -q
```

See [../docs/firmware.md](../docs/firmware.md) for the run protocol and metric definitions.
