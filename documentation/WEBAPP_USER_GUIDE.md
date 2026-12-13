# RAWCLIC Recovery Model — Web App User Guide (Zero Command Line)

**Author & Copyright:** Copyright © 2026 Empa, Matthias Roesslein  
**Licence:** CC BY 4.0 (MIT applies strictly to the unmodified upstream FutuRaM solver portions only; see `LICENSE`)  
**Companion illustrated PDF:** `documentation/WEBAPP_USER_GUIDE.pdf`

---

## 1. Quick Start — Launch in One Double-Click (No Command Line)

The **RAWCLIC Recovery Model Web App** lets you create brand-new product studies, edit transfer coefficients, inspect the common database and UNEP Metal Wheel, run Stages `00` → `05`, and browse all figures and Excel workbooks directly in your web browser — **without typing a single command**.

### How to Start the App
- **macOS (Finder):** Double-click **`Launch_Recovery_Model.command`** inside `RAWCLICRecoveryModel/`.
  - *(First-time macOS note: if macOS asks to confirm running a local script, right-click `Launch_Recovery_Model.command` → **Open** once.)*
- **Windows (File Explorer):** Double-click **`Launch_Recovery_Model.bat`** inside `RAWCLICRecoveryModel/`.
- **Positron / VS Code / PyCharm:** Open **`app.py`** and click **Run**.

Your browser opens automatically to **`http://127.0.0.1:8765/`**.

> **100% Local & Confidential:** The Web App runs strictly on your own computer (`127.0.0.1` loopback only). No data is ever uploaded to any cloud server. Any study created under **Private / Unpublished** is saved inside `data/raw/` (permanently excluded by `.gitignore`).

### How to Stop the App
Click **`Stop App`** in the top-right blue header bar (or close the launcher window / press `Ctrl+C`).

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

### Step 2 — Connect Inflows & Composition (Two Tiers)
- **Tier A — Upload Local CSV Tables (Fastest Start):**
  - Click **Choose CSV File** (or paste text) for:
    1. **`inputs.csv`** (`Year, Stock/Flow ID, Substance_main_parent, Value, Unit`) — comma or European semicolon (`;`) delimiters are both supported automatically.
    2. **`composition.csv`** (`Stock/ID, Layer 1, Layer 2, Layer 3, Layer 4, Value`, plus optional `Year`) — shares under each parent must sum to `1.0` (any missing remainder is tracked transparently as `rest`).
  - Want to practice first? Click **Load Sample Demo Dataset** to load a built-in example.
  - Click **Check CSV Format & Closure** — a green **CSV Check Passed!** card confirms entry flow ID, year span, product count, mass unit, and deepest layer before anything is written to disk.
- **Tier B — Connect Upstream Monte Carlo `.npy` Folder:**
  - Switch to the **Tier B** toggle, enter your upstream repository root (e.g., `../RAWCLICStockAndFlow`), `upstream_dir`, `flow`, `product`, `inflow_flow_id`, and deepest `child_layer`, then click **Verify Upstream `.npy` Folder**.

### Step 3 — Build the Process Network (With Live Flowsheet Preview)
1. Pick a ready-made starter flowsheet from the dropdown — **Depollution → Shredding → Multi-Metal Smelting**, **Dismantling vs. Shredding → Copper / Precious Metal Refining**, **Minimal 2-Stage Sorting → Recovery / Loss**, or **Copy flowsheet from any existing study** — and click **Load Template**.
2. Edit any cell or click **`+ Add Process Arrow`**:
   - **Input Flow / Output Flow:** Flow names connecting each processing stage.
   - **Keyed At:** Layer where the process separates mass (`product`, `component`, `material`, or `element`).
   - **Output Role:** `intermediate` (blue), `recovered` (green), `handoff` (grey, sent intact to a separate treatment chain), or `loss` (red).
   - **Metal Wheel Carrier:** Link smelters/refineries to one of the 10 UNEP Metal Wheel carrier systems (`Fe_steel`, `Cu_smelting`, `Al_remelting`, `REE_magnet`, `Battery_hydromet`, etc.) for automatic thermodynamic checks and Ring-4 zeros.
3. Watch the **Live Flowsheet Preview** update automatically as you edit arrows. For large multi-stage recovery networks, drag anywhere on the canvas to pan, scroll horizontally/vertically, hold `Ctrl`/`Cmd` + scroll (or click **`−` / `+` / `Fit` / `1:1`**) to zoom from `25%` to `250%`, drag the bottom-right corner to resize vertically, or click **`⛶ Full Screen`** (`Esc` to exit).

### Step 4 — Generate & Auto-Fill TCs, Then Register
1. Keep **Automatically pre-fill matching TCs from the Common Database** and **Apply UNEP Metal Wheel rules & Ring-4 thermodynamic zeros** checked.
2. Click **`Create Study, Generate case.xlsx & Register`**.
3. The app creates your folder, builds standardized `source`, `processes`, `TCs` (and optional `TCs_improved`) sheets in `case.xlsx` with soft-grey `auto (1 - others)` residual formatting, pre-fills every matching TC from the common database (never auto-filling `placeholder` rows), registers the study in `studies.csv`, and displays an immediate validation checklist with one-click buttons to **Open in TC Editor**, **Open `case.xlsx` in Excel**, or **Go to Run Pipeline**.

---

## 3. Tab 2 — Run Pipeline (`00` → `05`)

1. Pick your study from the **Active Study** dropdown (clearly tagged `[Private]` or `[Public]`).
2. Adjust **Years** (blank = all years, or e.g. `2020-2070, 5`), **Working Unit** (`kg`, `t`, `Mg`, `kt`, `Mt`), **Monte Carlo Draws** (click **`2,000 Fast`**, **`10,000 Check`**, or **`200,000 Production`**), and **Max RAM Budget** (zero disk paging is enforced automatically).
3. Click **Save Settings to `params.xlsx`** if you want those settings saved for Positron/Excel runs too.
4. Click any individual stage (**`Run 00`** through **`Run 04`**, or **`Run 99 (--code)`** to verify all automated test suites) — or click **`▶ Run Full Pipeline (00 → 04)`**.
5. Monitor live output in **Live Output & Diagnostics**, watch summary badges (`DONE`, `Errors`, `Warnings`, `Outputs written`), and click **`■ Stop Running Stage`** at any time to cancel cleanly.

> **Before pushing changes to GitHub:** Click **`Reset params.xlsx for GitHub`** in the top-right of Tab 2 so any private `[Private]` study selection is cleared from `params.xlsx` before committing.

---

## 4. Tab 3 — Edit Transfer Coefficients (Synced with `case.xlsx`)

- Select any study and choose **`TCs`** (current) or **`TCs_improved`** (future).
- Filter quickly to **`Blank rows only`**, **`Unbalanced groups (sum ≠ 1)`**, or **`Residual / auto rows`**, or type any material/flow in the search bar.
- **Live Group Sum indicator:** As you type into `Mode (value)`, the **Group Sum** pill updates immediately — green (`1.000`) when mass is conserved, red when a group needs balancing.
- **Zero-confusion residual handling:**
  - Check **Residual** on any loss/slag row → the row turns soft grey and locks `Min` / `Max` to **`auto (1 - others)`** (computed automatically as `1 − sum(other outputs)` on every Monte Carlo draw).
  - Or leave **Residual** unchecked and type exact mirror bounds on a 2-output split (e.g., `[0.85, 0.90, 0.95]` and `[0.05, 0.10, 0.15]`) — the table shows `auto mirror` and preserves the true triangular distribution without double-counting.
- **UNEP Metal Wheel Alerts:** Any thermodynamic conflict (e.g., Ring-4 element claimed as recovered or tramp element like Cu/Sn entering steelmaking) appears in plain English right above the table.
- Use **Auto-Fill Blanks from DB + Metal Wheel**, **Save Changes to `case.xlsx`**, or **Open `case.xlsx` in Excel** interchangeably — both stay 100% synchronized.

---

## 5. Tab 4 — Common Database, Translations & Metal Wheel

Browse all 7 canonical tables (`transfer_coefficients`, `metal_wheel`, `materials`, `processes`, `translations`, `studies`, `material_rules`) across either **Public (`data/database/`)** or **Private Local Overlay (`data/raw/database_local/`)**:
- **Colour-coded TC provenance:** Click any provenance pill (`measured` green, `peer_reviewed_literature` blue, `internet_source` teal, `pure_estimate` amber, `physical_rule` grey, `placeholder` rose) to filter instantly and inspect `source` and `estimation_method`.
- **Customize Plain-English Labels:** Switch to **`translations`**, enter any code name (e.g., `CW024A`) and plain-English display label (e.g., `Copper (CW024A)`), and click **Save Label (manual)**. Manual labels are preserved across every future database sync and immediately used in all figures and Excel sheets.
- Click **Open `recovery_database.xlsx`** to view or edit the colour-coded Excel workbook directly.

---

## 6. Tab 5 — Results & Publication Figure Gallery

Select any completed study to inspect all outputs in one place:
- **Figure Gallery (click any figure to zoom full screen, press `Esc` to close):**
  - **Essential Figures:** Metals-first **`material_fate`** (100%-stacked bars with 95% circular-recovery whiskers), **`total`** (Uncertainty-Halo Monte Carlo Sankey: inner band = `P2.5`, outer halo = `P97.5`), **`recovery_rate`**, **`over_time`**, **`pdf_all`**, **`structure`**, and **`structure_coefficients`**.
  - **Deterministic Sankeys (Stage `03`):** Single-value mode-solve Sankeys preserved permanently in `deterministic/` (never overwritten by Monte Carlo).
  - **Per-Metal MC Sankeys & Diagnostics (`detail/`):** Per-metal Uncertainty-Halo Sankeys, `convergence`, 6-metric `sensitivity`, `spread`, and `mode_vs_mean`.
- **Interactive Workbook Tables (Metals First):** Browse **`Material fate`**, **`Recovered`**, **`Sensitivity (GSA)`**, **`Mass balance`**, and **`Overview`** directly in the browser, or click **Open `recovery_results.xlsx`** / **Open Figures Folder**.

---

## 7. Quick Troubleshooting

| Situation | Simple Fix |
|---|---|
| macOS warns before opening `Launch_Recovery_Model.command` | Right-click `Launch_Recovery_Model.command` → **Open** once (macOS remembers your permission afterwards). |
| `CSV Check` flags missing columns or closure error | Ensure `inputs.csv` has `Year, Stock/Flow ID, Substance_main_parent, Value, Unit` and `composition.csv` shares sum to `<= 1.0` per parent. |
| A group badge in Tab 3 is red (e.g., `0.950`) | Adjust the `Mode (value)` values in that flow/material group until the green `1.000` badge appears, then click **Save Changes to `case.xlsx`**. |
| `MemoryBudgetExceeded` during Stage `04` | Lower **Monte Carlo Draws** (e.g., `10000` for checks), narrow **Years** (e.g., `2020-2070, 5`), or raise **Max RAM Budget** on Tab 2. |
| Want to commit public changes to GitHub safely | Click **Reset `params.xlsx` for GitHub** on Tab 2 first; all `data/raw/` private studies remain untouched and gitignored. |
