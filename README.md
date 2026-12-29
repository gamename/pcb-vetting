# pcb-vetting

## What this is for

This repository builds one Docker image, `ghcr.io/gamename/pcb-vetting`, that **vets a KiCad PCB design before it goes to fabrication**. The same image is meant to run in two places:

- **GitHub Actions CI** in a board repository, on pull requests and pushes.
- **Any workstation** that has Docker, with the board folder mounted into the container.

One command, `vet-pcb`, runs every check on a mounted board folder and writes **one combined report**, `vetting-report.md`, plus each tool's own logs. The board folder is mounted read-only and the checks run on a temporary copy, so a vetting run never changes the design.

The image is built **from the official KiCad image** and adds review tools and the standing checks on top of it. It contains **no board files**. Designs are confidential: the container is meant to run with networking off (`--network none`), and no check sends a design to an outside service.

The image is **public** in GitHub Container Registry, so board repos in any org can pull it. It holds tools only, never board files.

## What the official KiCad image already provides

Base image: `kicad/kicad:10.0.9-full`, pinned by digest (since Dec 20, 2026; earlier builds used the plain `kicad/kicad:10.0.9`):

```
FROM kicad/kicad:10.0.9-full@sha256:75ea7f8653b64b81df7c48a551b75fc5cc7bb5b477ebd3d7a5eff981763c9178
```

The `-full` variant is the same KiCad release plus the KiCad stock 3D model library in `/usr/share/kicad/3dmodels`. It is needed for the board render step, so every part shows up mounted on the board. It makes the image about 0.6 GB larger compressed.

- The digest is the manifest-list digest reported by Docker Hub's registry API on Dec 16, 2026, and it was checked by hashing the downloaded manifest. The linux/amd64 manifest digest is `sha256:95b9db852c7025111dcbe2cd774e2a102522fad71d74c0257807368513180793`. At that time the moving tag `kicad/kicad:10.0` pointed at the same digest.
- The base image is Debian 13 (trixie) with Python 3.13. It ships `kicad-cli` 10.0.9, the KiCad Python module `pcbnew`, wxPython, and the **KiCad stock symbol and footprint libraries** in `/usr/share/kicad`. The stock footprint libraries are what the footprint provenance check compares against.
- It does not ship `pip`, so the Dockerfile installs `python3-pip`, `python3-venv`, `git` and `ca-certificates`.

## What is added on top

| Added | Pinned version | Source |
|---|---|---|
| `kicad-cli` ERC/DRC step | 10.0.9 (from the base image) | official KiCad image |
| pcb-fab-gate (`pcb-gate`) | v1.16.0, commit `a0e39b4e2d3e16d1ce74662668970c29387c761d` | github.com/gamename/pcb-fab-gate (public) |
| kicad-verify | 0.6.0, commit `6c0e32278922e9fd23baf6d3b65b5bc223451968` | github.com/techmiguel/kicad-verify (not on PyPI) |
| kicad-happy, only as kicad-verify's engine | v2.3.1, commit `06840467ad0f5d76af45f64449b1f5ecb10f052f` | vendored in `vendor/kicad-happy/` |
| KiBot | 1.9.1 | PyPI `kibot==1.9.1`, plus `lxml==6.2.1` |
| pcb-inspector | 0.2.1, commit `c687f70a38cedb0da224a4e00ee1e85a91d90880` | github.com/takzen/pcb-inspector (not on PyPI) |
| akcli | 0.24.0 | PyPI `akcli-kicad==0.24.0` |
| no-consignment check | new script, `checks/no_consignment.py` | this repo |
| footprint provenance check (automated part) | new script, `checks/footprint_provenance.py` | this repo |
| JLC placement check | new script, `checks/jlc_placement.py` | this repo |
| `vet-pcb` entrypoint | `bin/vet-pcb` | this repo |

The versions are the ones used in local review runs on Dec 16, 2026. Each Python tool is installed in its own virtual environment under `/opt/vetting/` so their dependencies cannot clash. The Python dependencies of those tools are **not** individually pinned, so a rebuild later can pick up newer dependency releases.

### kicad-cli ERC and DRC (KiCad 10.0.9)

- **What it does:** `kicad-cli sch erc --severity-all` on the schematic and `kicad-cli pcb drc --all-track-errors --schematic-parity --refill-zones --severity-all` on the board. These are the same flags the fab gate uses. The JSON output is read, and any violation that is not marked excluded fails the step. Excluded violations are counted and reported.
- **Why:** KiCad's own electrical and design rule checks, including unconnected items and schematic-to-board parity, are the baseline.
- **Limits:** DRC only checks the rules configured in the project. It does not check rule areas (keepouts) from the command line; the fab gate's keepout step covers that. It does not check land patterns against maker drawings.

### pcb-fab-gate v1.16.0

- **What it does:** the fab gate's own checkers, run with the same commands as `gate.yml`: `arm` (design rules are armed, capability file present and fresh, no undeclared `ignore` severities), `canary` (proves the checkers can fail), `netlist` (connectivity against `connectivity.lock.json`), `keepout` (antenna rule area), `overlap` (independent clearance check), `via-in-pad`, `version` (silkscreen version, when a `VERSION` file or `version_file` exists) and `cpl` (JLC BOM/CPL generation and cross-check). It also produces `jlc_bom.csv` and `jlc_cpl.csv` in the output folder.
- **Why:** this is the gate a board using pcb-fab-gate already has to pass. Running it inside the vetting image gives the same checks on a workstation without GitHub Actions.
- **Where it comes from:** pcb-fab-gate is its own public repository, not part of a board repository, so the image clones it at the pinned tag and checks the commit. No board files come with it. The board repository supplies the design and, optionally, a `pcb-vetting.yml` with the same settings its fab-gate workflow uses (`project_dir`, `rf_board`, `keepout_zone_name`, `cpl_include_tht`, `version_file`). See `examples/pcb-vetting.yml`.
- **Limits:** this image runs the gate's checkers, but it does **not** replace the fab gate workflow. The gated fab package (Gerbers, drill, release) still comes only from the board repository's own fab-gate run. Settings matter: without `rf_board: true`, a missing antenna keepout is skipped rather than failed. `jlc_rotation_overrides.csv` in v1.16.0 is empty, and bottom-side rotation still needs checking in JLC's placement preview.

### kicad-verify 0.6.0

- **What it does:** runs `kicadverify verify <project> --gate fab`. It checks a fixed set of requirements (ERC, DRC, hygiene, connectivity, parity, pin map, footprints, 3D models, DFM against a fab profile, Gerber/BOM/CPL presence and consistency, and more) and gives each one a status: VERIFIED, FAILED, NOT_VERIFIABLE or NOT_RUN.
- **Why:** it adds checks the fab gate does not do, such as CPL position cross-checks and fab-profile DFM, and it lists what cannot be verified automatically.
- **Engine:** kicad-verify uses kicad-happy v2.3.1 for some detectors and would otherwise download it on first use. The engine is vendored into the image so nothing is downloaded at run time.
- **Limits and known false positives:**
  - Its built-in JLC profile `jlcpcb-1-2-layer-standard` is marked **UNCONFIRMED** by the tool itself. It can flag via drills and edge clearances that a board's own `pcb-capability.yml` allows.
  - It can report CPL position offsets for some parts. Those need checking in JLC's placement preview; they are not confirmed placement errors.
  - Without a board repository's `verification/pcb/` inputs (fab profile, approved footprint list, and so on) and without exported Gerbers, many requirements are NOT_VERIFIABLE, and the fab gate result is BLOCKED for that reason.
  - Because of this, `vet-pcb` reports kicad-verify's result but does not treat it as blocking.
  - `kicadverify review` (the Claude Code reviewer), `datasheets` (downloads PDFs) and `setup` (downloads the engine) are never called.

### KiBot 1.9.1

- **What it does:** runs the preflights in `config/kibot.kibot.yaml`: ERC, DRC with schematic parity and all track errors, zone fill check, and a check that the `LCSC` field looks like `C<digits>`. It also writes a BOM CSV and position files into the output folder.
- **Why:** an independent second run of ERC/DRC and a field check, from a different tool.
- **Limits and known false positives:** the `LCSC` field check warns on bare test pads, which have no part. It warns about description differences between grouped parts. It may also print warnings that it cannot find KiCad library folders. These warnings are reported as REVIEW, not as failures.
- **Install notes:** KiBot imports wxPython, which the base image provides as a Debian package, so its virtual environment is created with `--system-site-packages`. It also needs `lxml`. `PYTHONDONTWRITEBYTECODE` must not be set, because KiBot then fails at startup with a macros import error. All three points were found while replaying the install steps on the base image.

### pcb-inspector 0.2.1 (AI/vision review off)

- **What it does:** `pcb-inspector drc` (KiCad DRC/ERC through kicad-cli) and `pcb-inspector analyze` (layout heuristics such as decoupling distance, power trace width, differential pair skew and ground plane reference).
- **Why:** layout heuristics that ERC/DRC do not cover.
- **Vision off:** `config/pcb-inspector.rules.yaml` sets `enable_vision: false`, and `vet-pcb` never calls the `vision` or `mcp` commands. The vision review would send board renders to an outside AI service.
- **Limits:** the heuristics are advisory. Treat `analyze` findings as review items.

### akcli 0.24.0

- **What it does:** `akcli check` (ERC, power, BOM and layout checks on the schematic), `akcli review analyze` (advisory design review findings) and `akcli verify <schematic> <board>` (schematic-to-board net equivalence).
- **Why:** schematic-level checks such as missing decoupling, plus an independent schematic-vs-board comparison.
- **Limits:** findings are warnings to review. For example, a missing-decoupling finding should be checked against the part's datasheet. `akcli jlc` (network part search) is never called.

## Board render (pictures of the assembled board)

Every `vet-pcb` run writes pictures of the board with its components mounted into `board-render/` in the output folder, so they land in each board repo's `vetting-report` CI artifact:

| File | View |
|---|---|
| `board-top.png` | straight down on the top side |
| `board-bottom.png` | straight up at the bottom side |
| `board-iso-top.png` | 45° perspective of the top side |
| `board-iso-bottom.png` | 45° perspective of the bottom side |

- **How:** `checks/board_render.py` runs `kicad-cli pcb render` (KiCad's ray-traced 3D viewer, high quality, 2000 × 1500 px, no network). Parts use the KiCad stock 3D models from the `-full` base image plus any models the project ships itself (`${KIPRJMOD}` paths). Older version variables such as `${KICAD8_3DMODEL_DIR}` are pointed at the same stock library.
- **Missing parts are named:** a footprint that gets soldered but has no 3D model that resolves would be absent from the pictures, so the step lists each one (ref, side, footprint, missing model path) in the report and gives REVIEW. Footprints nothing is soldered to (board-only, or out of both BOM and position files, such as mounting holes and bare test pads) are not listed.
- **Not blocking.** A render failure is reported as ERROR but does not change the verdict. Skip with `--skip render`.
- Takes about 1.5 minutes per board on a 4-core runner.

## Standing checks

None of the third-party tools above performs these checks.

### No consignment (`checks/no_consignment.py`)

**Rule:** no component is ever consigned except by Tennis's explicit exception. Every component must be soldered onto the board by JLC. The only exception is the Walter card itself, which plugs into headers; those headers and everything else must be soldered by JLC.

For every board footprint and schematic symbol (including sub-sheets) it reports:

| Result | When |
|---|---|
| **FLAG** (blocking) | DNP is set on the board or schematic |
| **FLAG** (blocking) | excluded from the BOM or from position files, so JLC would not place it |
| **FLAG** (blocking) | a field, value or description says consigned, hand-soldered, customer supplied, do not place, not assembled, DNP or DNI |
| **FLAG** (blocking) | an assembled part with no LCSC number, so JLC cannot place it from the assembly BOM |
| **FLAG** (blocking) | a through-hole part while `cpl_include_tht` is false, because the fab gate then leaves it out of the JLC BOM/CPL |
| **FLAG** (blocking) | a schematic symbol that is on the board in the schematic but has no footprint on the board |
| **NOTE** | excluded from BOM/position files, but a bare copper feature with no paste and no plated hole (for example a bare test pad), so nothing is soldered |
| **ALLOWED_EXCEPTION** | the Walter card itself, identified by its value or footprint name (not by a description that only mentions Walter) |

A FLAG makes the overall verdict **BLOCKED**.

**Limits:** it reads flags and text in the design files. It cannot know about an exception Tennis granted unless the design records it, and it cannot see how a part is actually ordered.

An exception Tennis has approved for a specific board goes in that board's `pcb-vetting.yml` as `approved_exceptions: J5,J6` plus `approved_exceptions_reason:` (who approved it and when). Those refs report ALLOWED_EXCEPTION with the reason; nothing else changes.

### Footprint provenance (`checks/footprint_provenance.py`)

**Rule:** a footprint is trusted only if it is an unmodified KiCad stock library footprint. Silkscreen-only edits still count as stock. Every other footprint (project `*.pretty`, hand-drawn, script-generated, downloaded, or stock edited in place beyond silkscreen) is UNVERIFIED until checked against the maker's drawing.

The automated part, for each board footprint:

1. Finds where the footprint's library nickname points, using the project's `fp-lib-table`, otherwise the global table. It counts as a stock library only if that is `/usr/share/kicad/footprints/<nickname>.pretty`.
2. Normalises the board footprint (unflipped, 0 degrees, at the origin) and compares it with the stock copy: every pad's number, position, size, shape, rotation, drill, offset, layers and mask/paste margins; all graphics outside the silkscreen layers (copper, courtyard, fab and others); footprint zones; visible fields; and the SMD/through-hole attribute.
3. Reports **STOCK** if it is a stock library footprint with no differences beyond silkscreen, otherwise **UNVERIFIED** with the reason and the differences.

It **never** reports VERIFIED. STOCK only means "same as the KiCad stock library", not "matches the maker's drawing".

For every UNVERIFIED footprint the report includes an empty table for the **human drawing comparison**: ref, footprint, source drawing, pads checked, worst deviation, and result (VERIFIED, MISMATCH or NO DRAWING FOUND). That comparison checks pin 1, every pad including thermal pads, and for connectors the pitch, row spacing and position against the mating part. **MISMATCH or NO DRAWING FOUND is a fab blocker.** UNVERIFIED footprints are reported as REVIEW.

A synthetic test with unmodified stock footprints, a silkscreen-only edit, a flipped footprint, a pad edit and a non-stock library name gave the expected STOCK / STOCK / STOCK / UNVERIFIED / UNVERIFIED results.

**Limits:** footprint zones defined on all copper layers are treated as equal to the same zone on the board's copper layers, because KiCad trims them when a footprint is placed. 3D model assignments are not compared. Invisible extra metadata fields (such as LCSC or MPN) are ignored.

### JLC placement (`checks/jlc_placement.py`)

**Rule:** the placement file (CPL) uploaded to JLC must put every part on its pads, the right way round. JLC places *its own* footprint at the position and angle in the CPL. KiCad's origin and zero angle often differ from JLC's, so a CPL that agrees with KiCad can still put a connector millimetres off its pads or a chip on backwards.

The check reads the CPL itself, lays JLC's own footprint for each part on the board at that position and angle, and compares pad by pad. It is **blocking**, runs in every `vet-pcb`, and `--skip` cannot turn it off.

| Result | When |
|---|---|
| **FAIL** (blocking) | a pad is less than 50% covered by JLC's pad of the same number, because the part is off its pads or turned |
| **FAIL** (blocking) | a part is missing from the CPL, on the wrong side, or in the CPL but not assembled |
| **FAIL** (blocking) | JLC's footprint is not saved, or JLC publishes none. "Not checked" never counts as fine |
| **FAIL** (blocking) | a diode, LED, polarised capacitor or battery holder has + and - swapped. These are paired by name, not pad number: JLC numbers some LEDs and battery holders the other way round from KiCad |
| **REVIEW** | the pads line up but JLC numbers them differently (some switches), or JLC does not name + and - on a polarised part, or JLC's footprint has a pad our board does not, or the part is on the bottom: look at it in JLC's preview |

- **On FAIL** it writes `jlc-placement/corrected-cpl.csv`, which has itself passed the check. If JLC has no footprint for a part, that row is left as it was and the report names it. Commit it, set `order_cpl` in `pcb-vetting.yml`, and upload that file.
- **No network needed:** JLC's footprints are read from `<project_dir>/easyeda-saved/C<n>.json`, or from the folder named by `jlc_footprints` in `pcb-vetting.yml`. Use that when a change inside the project directory would need a new hardware version. Run `vet-jlc-order` once to get the folder, then commit it.
- **Self-test on every run:** a good part moved 0.85 mm, and one turned half way, must both fail. `tests/test_jlc_placement.py` runs during the image build, so an image whose check is broken cannot be published.
- **Bottom side:** JLC turns a part counter-clockwise looking at the side it is on. JLC's own preview confirmed this for five bottom parts on one board.
- **Which file is checked:** `order_cpl` if set, otherwise the fab gate's generated CPL. The report names the file.

It was added after a board where 14 of 46 parts were wrong in a CPL that had passed every other check. `pcb-gate cpl` compares the CPL with KiCad only. `pcb-gate placement` checks the origin but not the angle, and does not read the CPL.

**Limits:** for chips and connectors it trusts the pad numbers in JLC's footprint. JLC's own placement preview is still the last look before paying.

## Order-day checks: `vet-jlc-order`

`vet-pcb` runs with no network, so it cannot ask JLC about stock or look up a new part. On one reorder that let two problems reach the order screen: a part JLC could no longer supply, and a substitute whose JLC footprint origin was 0.8 mm off ours, so JLC placed it off its pads.

`vet-jlc-order` runs the JLC placement check and pcb-fab-gate's `stock` step on the files being ordered. It needs easyeda.com and jlcpcb.com, so run it **without** `--network none`; it sends only LCSC part numbers.

```
docker run --rm -v "$PWD:/work:ro" -v "$PWD/jlc-order-out:/out" \
  --entrypoint vet-jlc-order ghcr.io/gamename/pcb-vetting:main \
  /work [--bom rev1/jlcpcb/order-bom.csv] [--boards 10]
```

- **Placement:** the same JLC placement check as `vet-pcb`, on the CPL being uploaded (`--cpl` or `order_cpl`). It looks up any JLC footprint that is not saved and leaves the complete `easyeda-saved/` folder in the output to commit.
- **Stock:** exact LCSC number in JLC's parts search, stock ≥ designators × boards. Not found fails.
- Writes `jlc-order-report.md` / `.json`; exit 1 if either check fails or can't run. `examples/board-repo-vetting.yml` runs it on every PR and weekly (stock watch).

## Deliberately left out

| Tool | Why it is left out |
|---|---|
| kicad-preflight 0.7.1 | Supports KiCad 6 to 8 only; on KiCad 10 its blocking results were misreadings of the file format. |
| kicad-happy (as a separate check) | Its release gate failed on a test board because it does not recognise the "Manufacturer Part No" field, a false positive. It is included only as kicad-verify's internal engine. |
| VelaTrace 0.2.0 | Optional. It is a KiCad GUI plugin; the earlier local run used its rule engine through an exported netlist, not a supported command-line mode. Left out. |
| kisi v0.3.4 | Optional. Its command-line tool runs offline under Node.js, but it is a signal and power integrity tool for high-speed boards, and the earlier run noted the board file had no layer stackup. Left out; it can be added later. |
| Coppr | Its default mode uploads the project to Coppr's cloud, and its offline mode needs a separate program that is not publicly available. |
| KiLaunch | Publishes to public GitHub Pages. |

## Files in this repository

```
Dockerfile                          image build, FROM kicad/kicad:10.0.9-full pinned by digest
.dockerignore                       keeps board files out of the build context
bin/vet-pcb                         entrypoint: runs all checks, writes one report
bin/vet-jlc-order                   order-day checks (placement + JLC stock), needs network
checks/no_consignment.py            no-consignment check
checks/jlc_placement.py             JLC placement check (the CPL against JLC's own footprints)
tests/test_jlc_placement.py         its tests, run during the image build
checks/footprint_provenance.py      footprint provenance check, automated part
checks/board_render.py              3D board renders
config/kibot.kibot.yaml             KiBot preflights and outputs
config/pcb-inspector.rules.yaml     pcb-inspector settings, vision off
config/kicad-verify-params.yaml     notes on kicad-verify project inputs
examples/pcb-vetting.yml            optional per-board settings file
examples/board-repo-vetting.yml     example workflow for a board repo
.github/workflows/publish-image.yml build and publish the image to GHCR
vendor/kicad-happy/                 kicad-happy v2.3.1, kicad-verify's engine (MIT licence)
```

## Build

The build downloads the base image, Debian packages, and the pinned tools, so it needs network access. It does not need any board files.

```sh
git clone https://github.com/gamename/pcb-vetting
cd pcb-vetting
docker build -t pcb-vetting:local .
docker run --rm --network none pcb-vetting:local --versions
```

`--versions` prints the installed tool versions. Expect `kicad-cli 10.0.9`, kicad-verify 0.6.0, kibot 1.9.1, akcli-kicad 0.24.0 and pcb-inspector 0.2.1.

## Run on a workstation

Mount the board repository read-only at `/work` and an output folder at `/out`, with networking off:

```sh
mkdir -p vetting-out
docker run --rm --network none \
  -v "$PWD":/work:ro \
  -v "$PWD/vetting-out":/out \
  pcb-vetting:local /work
```

To use the published image instead of a local build, replace `pcb-vetting:local` with `ghcr.io/gamename/pcb-vetting:main` or a digest-pinned reference. The image is public, so no `docker login` is needed to pull it.

Options:

```
vet-pcb [BOARD_DIR] [--out DIR] [--project-dir DIR] [--rf-board]
        [--keepout-zone-name NAME] [--cpl-include-tht] [--version-file FILE]
        [--skip fabgate,kicad-verify,kibot,pcb-inspector,akcli,render] [--versions]
```

If the board folder contains more than one `.kicad_pro`, set `project_dir` in `pcb-vetting.yml` or pass `--project-dir`.

Exit code: 0 when no blocking check failed, 1 when a blocking check failed or could not run, 2 for a usage or setup error.

### The report

`vetting-out/vetting-report.md` has one row per check with a result: PASS, FAIL, REVIEW, ERROR or SKIPPED. The verdict is:

- **BLOCKED** if kicad-cli ERC or DRC, any pcb-fab-gate step, the JLC placement check, or the no-consignment check failed or could not run.
- **REVIEW NEEDED** if only advisory checks (kicad-verify, KiBot, pcb-inspector, akcli, footprint provenance, board render) reported findings.
- **NO BLOCKING RESULT** otherwise.

A clean report is not fabrication approval. The human steps listed at the end of the report still apply: the footprint drawing comparison, bottom-side rotation in JLC's placement preview, and escalation to JLCPCB support if orientation indicators disagree.

## Publish to GitHub Container Registry

The workflow `.github/workflows/publish-image.yml` builds the image on every push and pull request. A push to `main`, or a `vX.Y.Z` tag, also publishes it. A manual run publishes only when `publish` is set to true. It logs in to GHCR with the workflow's own `GITHUB_TOKEN` (`packages: write`), pushes `ghcr.io/gamename/pcb-vetting`, and then reports the package visibility (public).

Each published build is tagged `sha-<commit>`, and builds from `main` are also tagged `main`. The image version is set by `SVW_VETTING_VERSION` in the `Dockerfile` and shown by `vet-pcb --versions`. To keep CI on one exact build, pin it by digest: `ghcr.io/gamename/pcb-vetting@sha256:<digest>`.

## Run from a board repository's CI

`examples/board-repo-vetting.yml` shows a workflow that runs the published image in a board repository with `docker run --network none` and uploads the report as an artifact. Do not use a job-level `container:` with `options: --network none`: the runner also attaches its own network and the job fails. Before the first run, commit JLC's saved footprints (see [JLC placement](#jlc-placement-checksjlc_placementpy)), or the placement check fails. The image is public, so a board repository needs no package access grant to pull it.

## Status

The image is built and published by GitHub Actions on every push to `main`. Version 0.3.x adds the blocking JLC placement check and its build-time tests. The first version was drafted by replaying the install steps in an unpacked KiCad image before the workflow existed.
