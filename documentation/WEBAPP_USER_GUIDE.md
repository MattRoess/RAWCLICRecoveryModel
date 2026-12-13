# RAWCLIC Recovery Model — Web App User Guide (Zero Command Line)

**Author & Copyright:** Copyright © 2026 Empa, Matthias Roesslein  
**Licence:** CC BY 4.0 (MIT applies strictly to the unmodified upstream FutuRaM solver portions only; see `LICENSE`)  
**Companion illustrated PDF:** `documentation/WEBAPP_USER_GUIDE.pdf`

---

## 1. Quick Start — Launch in One Double-Click (No Command Line)

The **RAWCLIC Recovery Model Web App** lets you build new product studies from any Stock-and-Flow output, design or branch recycling flowsheets interactively, edit transfer coefficients and all 7 common database tables with automatic version backups, run Stages `00` → `05`, and browse all figures and Excel workbooks directly in your web browser — **without typing a single command**.

### How to Start the App
- **macOS (Finder):** Double-click **`Launch_Recovery_Model.command`** inside `RAWCLICRecoveryModel/`.
  - *(First-time macOS note: if macOS asks to confirm running a local script, right-click `Launch_Recovery_Model.command` → **Open** once.)*
- **Windows (File Explorer):** Double-click **`Launch_Recovery_Model.bat`** inside `RAWCLICRecoveryModel/`.
- **Positron / VS Code / PyCharm:** Open **`app.py`** and click **Run**.

Your browser opens automatically to **`http://127.0.0.1:8765/`**.

> **100% Local & Confidential:** The Web App runs strictly on your own computer (`127.0.0.1` loopback only). No data is ever uploaded to any cloud server. Any study created under **Private / Unpublished** is saved inside `data/raw/` (permanently excluded by `.gitignore`).

### How to Stop the App
Click **`Stop App`** in the top-right blue header bar (or close the launcher window / press `Ctrl+C`). Click any notification toast at the bottom-right to dismiss it immediately.

---

## 2. Tab 1 — Add a New Study Wizard (4 Guided Steps)

Use **`+ New Study Wizard`** whenever you want to plug a new product or Stock-and-Flow model into the recovery framework (e.g., solar PV modules, heat pumps, data centres, wind turbines, or humanoid robots).

### Step 1 — Basics & Data Privacy
1. Enter a short **Study ID** without spaces (e.g., `solar_pv_modules`) — used for the folder name and dropdown entry.
2. Enter a **Plain-English Study Title** and **Short Description**.
3. Choose **Data Confidentiality Scope**:
   - **Private / Unpublished (Recommended):** Saves into `data/raw/<study_id>/` and registers strictly inside `data/raw/database_local/studies.csv` (`harvest_public = False`). Never pushed to public GitHub.
   - **Public / Shareable Study:** Saves into `data/<study_id>/` and registers in `data/database/studies.csv`.
4. *(Optional)* Check **Include future improving TCs (`TCs_improved`)** and set the linear improvement window (e.g., `2025` → `2050`).

### Step 2 — Connect Inflows & Composition (Smart Material-Mix & DB Coverage)
- **Tier A — Upload Local CSV Tables or Paste Directly from Excel (Fastest Start):**
  - Click **Download `inputs.csv` Template** or **Download `composition.csv` Template** if you want a clean starting format, or click **Load Sample Demo Dataset** to test the workflow first.
  - Upload CSV files **or copy-paste directly from Excel (`Cmd+C` → `Cmd+V`)** — comma (`,`), European semicolon (`;`), and tab-separated (`\t`) Excel pastes are all auto-detected:
    1. **`inputs.csv`** (`Year, Stock/Flow ID, Substance_main_parent, Value, Unit`).
    2. **`composition.csv`** (`Stock/ID, Layer 1, Layer 2, Layer 3, Layer 4, Value`, plus optional `Year`) — shares under each parent must sum to `<= 1.0` (any missing remainder is tracked explicitly as `rest`).
  - Click **Check CSV Format & Closure** — the app verifies format and mass closure and displays the **Detected Material Mix & Common DB Coverage (Metals First)** panel showing:
    - Metals strictly first, non-metals last (classified via `material_rules.csv`).
    - Exact percentage of detected metals and materials already covered by non-placeholder TCs in the Common Database, plus any new materials needing TCs.
    - Competing technologies found in `processes.csv` (e.g., Metallurgical vs. Shredder routes).
    - A one-click **`✨ Apply Recommended Flowsheet & Go to Step 3 →`** button that pre-builds a ready-to-edit flowsheet tailored to your exact material mix and entry flow.
- **Tier B — Connect Upstream Monte Carlo `.npy` Folder:**
  - Switch to the **Tier B** toggle, enter your upstream repository root (e.g., `../RAWCLICStockAndFlow`), `upstream_dir`, `flow`, `product`, `inflow_flow_id`, and deepest `child_layer`, then click **Verify Upstream `.npy` Folder** — runs the same Metals-First Material-Mix & DB-Coverage analysis directly on the `.npy` stems without copying any files.

### Step 3 — Build & Branch the Process Network (Interactive Flowsheet + Node Inspector)
1. Start from **`✨ Recommended from Step 2 Material Mix`**, pick a built-in template (**Depollution → Shredding → Multi-Metal Smelting**, **Dismantling vs. Shredding**, **Minimal 2-Stage**), or **Copy flowsheet from any existing study**.
2. **Navigate large flowsheets comfortably:** Drag anywhere on the canvas to pan, scroll horizontally/vertically, hold `Ctrl`/`Cmd` + scroll (or click **`−` / `+` / `Fit` / `1:1`**) to zoom from `25%` to `250%`, drag the bottom-right corner to resize vertically, or click **`⛶ Full Screen`** (`Esc` to exit).
3. **Click any stock/flow box** in the SVG diagram (or its pill in the **`Highlight flow:`** bar below) to highlight it and open the **Interactive Node Inspector** with 3 focused tools:
   - **1. Attach Predefined Process (DB):** Pick any reusable process from `processes.csv` (processes matching your material mix are pinned at the top with live TC counts and UNEP Metal Wheel carrier systems) and edit the suggested output flow arrows before attaching.
   - **2. Switch or Branch Alternative Route:** Competing technologies for the highlighted stream (e.g., `Steel recovery (Metallurgical)` vs. `Steel recovery (Shredder)`) appear at the top — click **`Replace Existing Route`** to swap technology in place, or **`+ Add Parallel Alternative Route (Branch)`** to model two competing recycling routes side by side.
   - **3. Create New Custom Process:** Define a new process with main and loss output arrows, and optionally check **Also save new process to `processes.csv`** (routed cleanly to Public or Private Local DB with automatic validation and backup).
4. **Fearless editing with `↶ Undo` & Live Graph Checks:** Click **`↶ Undo`** (up to 20 steps) to revert any change. The **Live Graph Sanity Strip** below the diagram continuously verifies that the network is connected, acyclic, aligned with Step 2's entry flow, and free of dead-end `intermediate` flows.

### Step 4 — Pre-Flight Check, Auto-Fill TCs & Register
1. Review the **Pre-Flight Checklist** (green `✓` confirms Study ID, inputs, and acyclic flowsheet; any missing item offers a one-click **`Fix in Step X`** link).
2. Keep **Automatically pre-fill matching TCs from the Common Database** and **Apply UNEP Metal Wheel rules & Ring-4 thermodynamic zeros** checked, then click **`Create Study, Generate case.xlsx & Register`**.
3. The app creates your folder, writes standardized `source`, `processes`, `TCs` (and optional `TCs_improved`) sheets with soft-grey `auto (1 - others)` residual formatting, pre-fills every matching non-placeholder TC, registers the study in `studies.csv`, and provides one-click buttons to open the **TC Editor**, **Excel**, or **Run Pipeline**.

---

## 3. Tab 2 — Run Pipeline (`00` → `05`)

1. Pick your study from the **Active Study** dropdown (tagged `[Private]` or `[Public]`, showing case counts for multi-case studies).
2. Adjust **Years** (blank = all years, or e.g. `2020-2070, 5`), **Working Unit** (`kg`, `t`, `Mg`, `kt`, `Mt`), **Monte Carlo Draws** (**`2,000 Fast`**, **`10,000 Check`**, or **`200,000 Production`**), and **Max RAM Budget** (zero disk paging is enforced automatically).
3. Whenever you adjust a setting, an amber **`Unsaved settings`** badge appears next to **Save Settings to `params.xlsx`** — if you click a stage button before saving, the app prompts to save your changes first so runs never silently use stale parameters.
4. Click any individual stage (**`Run 00`** through **`Run 05 Combine`**, or **`Run 99 (--code)`** to run all automated verification tests) — or click **`▶ Run Full Pipeline (00 → 04)`**.
5. Monitor live progress in **Live Output & Diagnostics**, click **`■ Stop Running Stage`** to cancel cleanly, and click **`View Results & Figures →`** as soon as Stage `03`, `04`, or `05` finishes.

> **Before pushing changes to GitHub:** Click **`Reset params.xlsx for GitHub`** in the top-right of Tab 2 so any `[Private]` study selection is cleared from `params.xlsx` before committing.

---

## 4. Tab 3 — Edit Transfer Coefficients (Safe Drafts, Auto-Residuals & Version History)

- Select any study — for multi-case studies (`batteries`, `electronics`, `combined`), a secondary **`Case / Sub-stream`** selector appears automatically so you can inspect and edit every individual case (`battery_lfp`, `battery_nmc_high`, `bev_electronics_boards`, etc.).
- Filter quickly to **`Blank rows only`**, **`Unbalanced groups (sum ≠ 1)`**, or **`Residual / auto rows`**, or search by material, flow, or source.
- **Safe Unsaved Draft Bar:** Edits stay in an amber draft (with amber left borders on modified rows and a live changed-row counter) until you click **`Save & Sync to case.xlsx`** or **`Discard Draft`**. Switching studies/sheets or closing the tab warns if unsaved edits exist.
- **Instant Residual Auto-Balancing:**
  - Tick **`Residual`** on any loss/slag row → the app immediately computes **`Mode (value) = 1 − sum(other outputs)`**, shades the row soft grey, sets `Min`/`Max` to **`auto (1 - others)`**, and turns the Group Sum badge green (`1.000`). If you later edit another output in that same group, the single residual sibling updates automatically.
  - Or leave **`Residual`** unchecked and enter exact mirror bounds on a 2-output split (e.g., `[0.85, 0.90, 0.95]` and `[0.05, 0.10, 0.15]`) — the table tags `auto mirror` and preserves exact un-squared triangular uncertainty.
- **1-Click `↑ DB` Promote:** Click **`↑ DB`** at the right end of any completed TC row to jump to Tab 4 with the **Add Transfer Coefficient** drawer pre-filled with that row's process, target, bounds, provenance, and source (routing private studies safely to the Private Local Overlay).
- **External Excel Conflict Guard & `⏱ Version History`:** Every save automatically archives a `.history/*.zip` snapshot first (up to 30 kept, iCloud-safe and gitignored). If `case.xlsx` was edited externally in Excel while open in the Web App, saving raises a clean **External File Change Detected** dialog (**Reload Latest from Disk** vs. **Overwrite with My Draft** — which still backs up the Excel version first). Click **`⏱ Version History`** anytime to create named checkpoints, **Preview Diff** row-by-row, or **Restore This Version** (always undoable).

---

## 5. Tab 4 — Common Database, Validated Edit/Append & UNEP Metal Wheel

Explore, edit, and append across all **7 canonical tables** (`transfer_coefficients`, `metal_wheel`, `materials`, `processes`, `translations`, `studies`, `material_rules`) in either **Public (`data/database/`)** or **Private Local Overlay (`data/raw/database_local/`)**:

- **Validated Add / Edit / Delete Slide-Over Drawer:** Click **`+ Add <Entry>`** (top-right) or **`Edit`** on the leftmost column of any row. Every change is validated before writing, protected by external-edit conflict detection, backed up in `.history/`, written atomically to CSV, and synced immediately to `recovery_database.xlsx`.
- **Smart Guardrails per Table:**
  - **`transfer_coefficients`:** Quick-Fill Process picker from `processes.csv`, colour-coded provenance legend (`measured`, `peer_reviewed_literature`, `internet_source`, `pure_estimate`, `physical_rule`, `placeholder`), automatic `TC_XXXX` numbering, `0 ≤ Min ≤ Mode ≤ Max ≤ 1` enforcement, required `estimation_method` for `pure_estimate`, and live **UNEP Metal Wheel** thermodynamic checks.
  - **`processes`:** Carrier systems validated against `metal_wheel.csv`; deletion blocked if any TC still references that `process_id`.
  - **`materials`:** All rows imported from `RAWCLICMaterials` are **protected** (canonical fields locked read-only and deletion forbidden; click **`Aliases`** to edit local aliases/notes, or click **`+ Add Material Entry`** for new custom materials).
  - **`metal_wheel`:** Locked **Read-Only Reference** by default to protect published UNEP (2013) thermodynamic rules; toggle **Unlock Expert Editing** (with confirmation) when needed.
  - **`studies`:** Public `studies.csv` automatically refuses private paths (`data/raw/...`, `data/heat_pump*`) so unpublished studies can never leak to GitHub.
  - **`material_rules`:** Validates regex patterns before saving.
  - **`translations`:** Manual labels (`origin = manual`) persist across every Stage `01` sync and appear on all figures and workbooks.
- **Row Limit & Version History:** Switch **`Rows: Show 250 / Show 500 / Show 1,000`** next to the row count bar, click provenance filter chips, or click **`⏱ Version History`** to inspect diffs and restore any prior database snapshot (regenerating `recovery_database.xlsx` automatically).

---

## 6. Tab 5 — Results & Publication Figure Gallery

Select any completed study (and **`Case / Sub-stream`** for multi-case studies) to inspect all outputs in one place:
- **Figure Gallery (click any figure to zoom full screen, press `Esc` to close):**
  - **Essential Figures:** Metals-first **`material_fate`** (100%-stacked bars with 95% circular-recovery whiskers), **`total`** (Uncertainty-Halo Monte Carlo Sankey: inner band = `P2.5`, outer halo = `P97.5`), **`recovery_rate`**, **`over_time`**, **`pdf_all`**, **`structure`**, and **`structure_coefficients`**.
  - **Deterministic Sankeys (Stage `03`):** Single-value mode-solve Sankeys preserved permanently in `deterministic/` (never overwritten by Monte Carlo).
  - **Per-Metal MC Sankeys & Diagnostics (`detail/`):** Per-metal Uncertainty-Halo Sankeys, `convergence`, 6-metric `sensitivity`, `spread`, and `mode_vs_mean`.
- **Interactive Workbook Tables (Metals First):** Browse **`Material fate`**, **`Recovered`**, **`Sensitivity (GSA)`**, **`Mass balance`**, and **`Overview`**, or click **Open `recovery_results.xlsx`** / **Open Figures Folder**.

---

## 7. Quick Troubleshooting

| Situation | Simple Fix |
|---|---|
| macOS warns before opening `Launch_Recovery_Model.command` | Right-click `Launch_Recovery_Model.command` → **Open** once (macOS remembers your approval thereafter). |
| `External File Change Detected` popup appears when saving | The file was edited in Excel while open in the Web App. Click **Reload Latest from Disk (Recommended)** to keep Excel edits, or **Overwrite with My Draft** (a `.history/` backup of the Excel version is saved automatically first). |
| Accidentally changed or deleted a TC or database row | Click **`⏱ Version History`** on Tab 3 or Tab 4, click **Preview Diff** to verify, and click **Restore This Version** (restoring also backs up your current state first). |
| Pasting tables straight from Excel into Step 2 | Select the cells in Excel, press `Cmd+C` / `Ctrl+C`, paste directly into the Step 2 box, and click **Check CSV Format & Closure** — tab-separated Excel paste is supported automatically. |
| A Group Sum badge in Tab 3 is red (e.g., `0.950`) | Tick **Residual** on the loss/slag row to auto-calculate `1 − sum(others)` cleanly, or adjust `Mode (value)` cells until the green `1.000` badge appears, then click **Save & Sync to `case.xlsx`**. |
| `MemoryBudgetExceeded` during Stage `04` | Lower **Monte Carlo Draws** (e.g., `10000` for checks), narrow **Years** (e.g., `2020-2070, 5`), or raise **Max RAM Budget** on Tab 2. |
| Want to commit public changes to GitHub safely | Click **Reset `params.xlsx` for GitHub** on Tab 2 first; all `data/raw/` private studies and `.history/` backups stay local and gitignored. |
