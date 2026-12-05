# ESP-Edge

Empirical study of mixed-criticality interference on the dual-core **ESP32-S3-N16R8**: a 1 kHz hard real-time control loop next to INT8 inference over Octal PSRAM, Wi-Fi flooding and Flash writes, under four isolation configurations (A: default SMP, B: core pinning, C: + heap partitioning, D: + IRAM/DRAM placement).

| Path | Contents |
|---|---|
| [docs/literature/](docs/literature/) | Literature review, reading notes, BibTeX, draft Related Work |
| [docs/experiment-plan.md](docs/experiment-plan.md) | Stress matrix S0 to S5 and measurement rules |
| [docs/firmware.md](docs/firmware.md) | Firmware design, build, run protocol, host tool, design findings |
| [firmware/](firmware/) | ESP-IDF v5.5.6 project, one build per config: `idf.py -B build/D -DBENCH=D build` |
| [tools/](tools/) | `python -m espedge`: campaign runner, network flood, metrics, IEEE figures |

Prebuilt images for every config come from CI on `main` (artifact `espedge-firmware-all`; tag `vX.Y` to publish a GitHub release). See [docs/firmware.md](docs/firmware.md#build-and-flash).

Status: literature phase done; firmware and tools build and pass CI; hardware runs pending.
