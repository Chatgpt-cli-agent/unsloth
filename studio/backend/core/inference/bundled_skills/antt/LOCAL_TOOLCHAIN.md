# Local Rattle & AnTT Environment (This Machine)

Use these existing paths. Do not re-clone, reinstall, or re-bootstrap the compiler.

- **Rattle repository root:** `/home/thegrimreaper/Motherboard_Motel/rattle`
- **Rattle Bazel workspace root:** `/home/thegrimreaper/Motherboard_Motel/rattle/rattle`
- **Rattle compiler binary:** `/home/thegrimreaper/Motherboard_Motel/rattle/rattle/build/rattle`
- **AnTT proof checker (glibc release):** `/home/thegrimreaper/Motherboard_Motel/rattle/rattle/build/cargo/release/antt`
- **AnTT proof checker (musl release):** `/home/thegrimreaper/Motherboard_Motel/rattle/rattle/build/cargo/x86_64-unknown-linux-musl/release/antt`
- **Bazel / Bazelisk:** `/usr/local/bin/bazel`
- **Official documentation (local):**
  - `/home/thegrimreaper/Motherboard_Motel/rattle/README.md`
  - `/home/thegrimreaper/Motherboard_Motel/rattle/rattle/docs/GUIDE.md`
  - `/home/thegrimreaper/Motherboard_Motel/rattle/rattle/docs/REFERENCE.md`
  - `/home/thegrimreaper/Motherboard_Motel/rattle/rattle/docs/THREAT_MODEL.md`
  - `/home/thegrimreaper/Motherboard_Motel/rattle/rattle/docs/BY_HAND.md`
- **Official documentation (upstream):** `https://github.com/anthropics/rattle`
- **Reference fixture (`budgetprobe`):** `/home/thegrimreaper/Motherboard_Motel/rattle/rattle/tests/programs/budgetprobe`
  - Verified full build: `bazel build //tests/programs/budgetprobe:budgetprobe` (run from `/home/thegrimreaper/Motherboard_Motel/rattle/rattle`)
  - Incremental check (NOT final acceptance): `bazel run //tests/programs/budgetprobe:budgetprobe.dev`

## Verification & Safety Rules

- Rattle is an **unaudited research preview**, not production-ready.
- Never claim formal verification based only on `.dev` or `antt check --allow-holes`.
- Final verification requires a full verified build (`bazel build ...` or `antt check ...` without `--allow-holes`) exiting with code `0`, with zero open proof obligations, zero counterexamples, and zero unauthorized shortcuts.
- Never pass `--unproved`, set `proved = False`, weaken `ensures`, strengthen `requires`, or add unauthorized `axiom`s to make a check pass.
- A successful proof establishes only the stated contract under its assumptions — never claim it verifies unrelated components or an entire application.
