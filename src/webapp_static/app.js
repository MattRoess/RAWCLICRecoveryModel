/* RAWCLIC Recovery Model — Zero-Dependency Frontend Controller */
'use strict';

const state = {
  app: null,
  wizardStep: 1,
  wizardTier: 'local',
  wizardTemplates: [],
  processCatalog: [],
  sampleInputs: '',
  sampleComp: '',
  wizardProcs: [],
  wizardProcHistory: [],
  wizardBooted: false,
  wizardInspect: null,
  wizardAnalysis: null,
  selectedFlowNode: null,
  niMode: 'attach',
  flowZoom: 1.0,
  flowBaseW: 920,
  flowBaseH: 260,
  flowFullscreen: false,
  runSettingsDirty: false,
  tcData: null,
  tcBaseline: [],
  tcDirtyRows: new Set(),
  tcLastStudy: '',
  tcLastCase: '',
  tcLastSheet: 'TCs',
  dbOriginFilter: '',
  dbMtime: '',
  dbMtimeStr: '',
  dbHistoryCount: 0,
  dbSchema: null,
  dbRows: [],
  dbExpertUnlock: false,
  dbEditCtx: null,
  historyCtx: null,
  pendingConflict: null,
  resultsData: null,
  figGroup: 'essential',
  resSheet: 'Material fate',
  activeJobId: null,
  jobTimer: null,
  jobLineCursor: 0,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function toast(msg, kind = '') {
  const el = $('#toast');
  el.textContent = msg;
  el.className = `toast ${kind}`;
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add('hidden'), 4200);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || `Request failed (${res.status})`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

async function openLocalPath(path) {
  try {
    await api('/api/open-path', { method: 'POST', body: JSON.stringify({ path }) });
    toast(`Opened ${path}`, 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

/* ======================================================================
   Navigation & Global State
   ====================================================================== */

function switchTab(tabId) {
  $$('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tabId));
  $$('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === `tab-${tabId}`));
  window.scrollTo({ top: 0, behavior: 'instant' });
  if (tabId === 'tcs' && !state.tcData) loadTCs();
  if (tabId === 'database') loadDatabase();
  if (tabId === 'results') loadResults();
}

function downloadTextFile(filename, content) {
  const blob = new Blob([content], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function syncSubCaseDropdown(studySelId, wrapId, caseSelId) {
  const sid = $(studySelId)?.value;
  const st = (state.app?.studies || []).find((s) => s.study_id === sid);
  const wrap = $(wrapId);
  const sel = $(caseSelId);
  if (!wrap || !sel) return '';
  const folders = st?.folders || [];
  if (folders.length > 1) {
    const prev = sel.value;
    sel.innerHTML = folders
      .map((f) => {
        const name = f.split('/').pop() || f;
        return `<option value="${esc(f)}" ${f === prev ? 'selected' : ''}>${esc(name)} (${esc(f)})</option>`;
      })
      .join('');
    if (!folders.includes(sel.value)) sel.value = folders[0];
    wrap.classList.remove('hidden');
    return sel.value;
  }
  wrap.classList.add('hidden');
  sel.innerHTML = st?.primary_folder ? `<option value="${esc(st.primary_folder)}">${esc(st.primary_folder)}</option>` : '';
  return st?.primary_folder || '';
}

function populateStudyDropdowns() {
  const studies = state.app?.studies || [];
  const activeId = state.app?.settings?.['run.study'] || '';

  const buildOptions = (selectedId) =>
    studies
      .map((s) => {
        const tag = s.scope === 'private' ? '[Private]' : '[Public]';
        const multi = (s.folders?.length || 0) > 1 ? ` · ${s.folders.length} cases` : '';
        const sel = s.study_id === selectedId ? 'selected' : '';
        return `<option value="${esc(s.study_id)}" ${sel}>${esc(s.study_id)} ${tag}${multi} — ${esc(s.combine_title || s.primary_folder)}</option>`;
      })
      .join('');

  const defaultSel = studies.some((s) => s.study_id === activeId)
    ? activeId
    : studies[0]?.study_id || '';

  for (const id of ['#run-study', '#tc-study', '#res-study']) {
    const el = $(id);
    const prev = el.value;
    const chosen = studies.some((s) => s.study_id === prev) ? prev : defaultSel;
    el.innerHTML = buildOptions(chosen);
  }
  syncSubCaseDropdown('#tc-study', '#tc-case-wrap', '#tc-case');
  syncSubCaseDropdown('#res-study', '#res-case-wrap', '#res-case');
  updateRunStudyMeta();
}

function updateRunStudyMeta() {
  const sid = $('#run-study').value;
  const st = (state.app?.studies || []).find((s) => s.study_id === sid);
  if (!st) return;
  $('#run-study-desc').textContent = `${st.data_folder}${st.description ? ' · ' + st.description : ''}`;
  if (st.years && !$('#run-years').dataset.touched) {
    $('#run-years').value = st.years;
  }
}

async function loadState() {
  state.app = await api('/api/state');
  const s = state.app.settings;

  const ramTxt = state.app.ram_gb
    ? `RAM Budget: ${state.app.safe_ram_budget_gb} / ${state.app.ram_gb} GB (0 paging)`
    : `RAM Budget: ${state.app.safe_ram_budget_gb} GB`;
  $('#ram-pill').textContent = ramTxt;
  if (state.app.public_only) {
    $('#privacy-pill').textContent = '100% Local · 127.0.0.1';
  }

  $('#run-unit').innerHTML = (state.app.vocabularies.working_units || [])
    .map((u) => `<option value="${esc(u)}" ${u === s['run.working_unit'] ? 'selected' : ''}>${esc(u)}</option>`)
    .join('');
  $('#run-years').value = s['run.years'] || '';
  $('#run-draws').value = s['data.draws'] || 10000;
  $('#run-ram').value = s['monte_carlo.memory_budget_gb'] || 8;
  $('#run-sumrule').value = s['monte_carlo.sum_to_one'] || 'condition';
  if ($('#run-metal-wheel')) $('#run-metal-wheel').checked = s['figures.metal_wheel'] !== false;
  setRunSettingsDirty(false);

  populateStudyDropdowns();
}

function setRunSettingsDirty(dirty) {
  state.runSettingsDirty = Boolean(dirty);
  const el = $('#run-settings-dirty');
  if (el) el.classList.toggle('hidden', !state.runSettingsDirty);
}

/* ======================================================================
   TAB 1: NEW STUDY WIZARD
   ====================================================================== */

function setWizardStep(step) {
  state.wizardStep = step;
  $$('.step-pill').forEach((btn) => {
    const n = Number(btn.dataset.step);
    btn.classList.toggle('active', n === step);
    btn.classList.toggle('done', n < step);
  });
  $$('.wizard-pane').forEach((pane) => {
    pane.classList.toggle('active', Number(pane.dataset.stepPane) === step);
  });
  window.scrollTo({ top: 0, behavior: 'instant' });
  if (step === 3) renderFlowPreview(true);
  if (step === 4) renderWizardSummary();
}

function pushWizardProcUndo() {
  if (!state.wizardBooted) return;
  state.wizardProcHistory.push(state.wizardProcs.map((r) => ({ ...r })));
  if (state.wizardProcHistory.length > 20) state.wizardProcHistory.shift();
  updateWizardUndoBtn();
}

function updateWizardUndoBtn() {
  const btn = $('#btn-wiz-undo');
  if (!btn) return;
  const n = state.wizardProcHistory.length;
  btn.disabled = n === 0;
  btn.textContent = n ? `↶ Undo (${n})` : '↶ Undo';
}

function undoWizardProc() {
  if (!state.wizardProcHistory.length) return;
  state.wizardProcs = state.wizardProcHistory.pop();
  updateWizardUndoBtn();
  renderProcessTable();
  renderFlowPreview(false);
  renderNodeInspector();
  toast('Undid last flowsheet change');
}

async function initWizardTemplates() {
  const data = await api('/api/wizard/templates');
  state.wizardTemplates = data.templates || [];
  state.processCatalog = data.process_catalog || [];
  state.sampleInputs = data.sample_inputs_csv || '';
  state.sampleComp = data.sample_composition_csv || '';

  refreshWizardTemplateDropdown();
  applySelectedTemplate();
  state.wizardBooted = true;
  updateWizardUndoBtn();
}

function refreshWizardTemplateDropdown() {
  const sel = $('#wiz-template-select');
  const prev = sel.value;
  const opts = [];
  if (state.wizardAnalysis?.suggested_processes?.length) {
    opts.push(`<option value="__recommended__">✨ Recommended from Step 2 Material Mix (${state.wizardAnalysis.suggested_processes.length} arrows)</option>`);
  }
  for (const t of state.wizardTemplates) {
    opts.push(`<option value="${esc(t.id)}">${esc(t.name)}</option>`);
  }
  sel.innerHTML = opts.join('');
  if (prev && Array.from(sel.options).some((o) => o.value === prev)) {
    sel.value = prev;
  }
}

function applySelectedTemplate() {
  pushWizardProcUndo();
  const id = $('#wiz-template-select').value;
  if (id === '__recommended__' && state.wizardAnalysis?.suggested_processes?.length) {
    $('#wiz-template-desc').textContent = 'Auto-built from your Step 2 material mix, material_rules.csv, processes.csv, and UNEP Metal Wheel carrier systems.';
    state.wizardProcs = state.wizardAnalysis.suggested_processes.map((r) => ({ ...r }));
    state.selectedFlowNode = state.wizardAnalysis.inflow_flow_id || state.wizardProcs[0]?.Input_FlowID || null;
    renderProcessTable();
    renderFlowPreview();
    renderNodeInspector();
    return;
  }
  const tpl = state.wizardTemplates.find((t) => t.id === id) || state.wizardTemplates[0];
  if (!tpl) return;
  $('#wiz-template-desc').textContent = tpl.description || '';
  state.wizardProcs = (tpl.processes || []).map((r) => ({ ...r }));
  state.selectedFlowNode = null;
  renderProcessTable();
  renderFlowPreview();
  renderNodeInspector();
}

function applyRecommendedFlowsheet(goToStep3 = true) {
  if (!state.wizardAnalysis?.suggested_processes?.length) return;
  refreshWizardTemplateDropdown();
  $('#wiz-template-select').value = '__recommended__';
  applySelectedTemplate();
  if (goToStep3) setWizardStep(3);
  toast('Loaded recommended flowsheet from your Stock-and-Flow material mix — click any node to customize or branch routes', 'ok');
}

async function refreshProcessCatalog() {
  try {
    const data = await api('/api/wizard/processes');
    state.processCatalog = data.processes || [];
  } catch (_) {}
}

function renderProcessTable() {
  const roles = state.app?.vocabularies?.roles || ['intermediate', 'recovered', 'loss', 'handoff'];
  const layers = state.app?.vocabularies?.keyed_at || ['product', 'component', 'material', 'element'];
  const carriers = [''].concat(state.app?.vocabularies?.carrier_systems || []);
  const tbody = $('#wiz-proc-table tbody');

  tbody.innerHTML = state.wizardProcs
    .map(
      (r, i) => `
      <tr data-idx="${i}">
        <td><input type="text" data-col="Input_FlowID" value="${esc(r.Input_FlowID)}" /></td>
        <td><input type="text" data-col="Output_FlowID" value="${esc(r.Output_FlowID)}" /></td>
        <td><input type="text" data-col="process" value="${esc(r.process)}" /></td>
        <td><input type="text" data-col="technology" value="${esc(r.technology)}" /></td>
        <td><select data-col="keyed_at">${layers
          .map((l) => `<option value="${esc(l)}" ${l === r.keyed_at ? 'selected' : ''}>${esc(l)}</option>`)
          .join('')}</select></td>
        <td><select data-col="role">${roles
          .map((rl) => `<option value="${esc(rl)}" ${rl === r.role ? 'selected' : ''}>${esc(rl)}</option>`)
          .join('')}</select></td>
        <td><select data-col="carrier_system">${carriers
          .map((c) => `<option value="${esc(c)}" ${c === (r.carrier_system || '') ? 'selected' : ''}>${esc(c || '— none —')}</option>`)
          .join('')}</select></td>
        <td><button type="button" class="btn btn-outline btn-sm btn-del-proc" data-idx="${i}" title="Remove row">×</button></td>
      </tr>`
    )
    .join('');
}

function applyFlowZoom(nextZoom) {
  const z = Math.min(2.5, Math.max(0.25, Number(nextZoom) || 1.0));
  state.flowZoom = Math.round(z * 100) / 100;
  const svg = $('#wiz-flow-svg');
  if (svg) {
    svg.style.width = `${Math.round(state.flowBaseW * state.flowZoom)}px`;
    svg.style.height = `${Math.round(state.flowBaseH * state.flowZoom)}px`;
  }
  const ro = $('#flow-zoom-readout');
  if (ro) ro.textContent = `${Math.round(state.flowZoom * 100)}%`;
}

function fitFlowToViewport() {
  const vp = $('#wiz-flow-viewport');
  if (!vp) return;
  const availW = Math.max(200, vp.clientWidth - 28);
  const availH = Math.max(160, vp.clientHeight - 28);
  const scale = Math.min(1.15, availW / state.flowBaseW, availH / state.flowBaseH);
  applyFlowZoom(scale);
  vp.scrollLeft = 0;
  vp.scrollTop = 0;
}

function renderFlowPreview(autoFit = false) {
  const svg = $('#wiz-flow-svg');
  const statsEl = $('#wiz-flow-stats');
  const edges = state.wizardProcs.filter((r) => r.Input_FlowID && r.Output_FlowID);
  if (!edges.length) {
    state.flowBaseW = 900;
    state.flowBaseH = 220;
    svg.setAttribute('viewBox', '0 0 900 220');
    svg.innerHTML = '<text x="450" y="110" text-anchor="middle" fill="#6b7785" font-size="14">Add process arrows below to preview the plant flowsheet.</text>';
    if (statsEl) statsEl.textContent = '(0 flows, 0 arrows)';
    const pillBar = $('#wiz-node-pills');
    if (pillBar) pillBar.innerHTML = '';
    renderFlowGraphSanity();
    applyFlowZoom(1.0);
    return;
  }

  // Topological column assignment
  const nodes = [];
  const roleOf = {};
  const metaOf = {};
  for (const e of edges) {
    if (!nodes.includes(e.Input_FlowID)) nodes.push(e.Input_FlowID);
    if (!nodes.includes(e.Output_FlowID)) nodes.push(e.Output_FlowID);
    if (e.role) roleOf[e.Output_FlowID] = e.role;
    metaOf[e.Output_FlowID] = e;
  }
  const col = Object.fromEntries(nodes.map((n) => [n, 0]));
  for (let pass = 0; pass < nodes.length + 2; pass++) {
    let changed = false;
    for (const e of edges) {
      if (col[e.Output_FlowID] <= col[e.Input_FlowID]) {
        col[e.Output_FlowID] = col[e.Input_FlowID] + 1;
        changed = true;
      }
    }
    if (!changed) break;
  }
  const maxCol = Math.max(1, ...Object.values(col));
  // Align pure terminal sinks on the rightmost column
  const sources = new Set(edges.map((e) => e.Input_FlowID));
  for (const n of nodes) {
    if (!sources.has(n)) col[n] = maxCol;
  }

  const byCol = {};
  for (const n of nodes) {
    byCol[col[n]] = byCol[col[n]] || [];
    byCol[col[n]].push(n);
  }

  // Generous un-squashed logical canvas dimensions so large networks stay readable
  const boxW = 192;
  const boxH = 34;
  const colGap = 86;
  const padX = 28;
  const padY = 22;
  const rowStep = 50;
  const maxRows = Math.max(...Object.values(byCol).map((arr) => arr.length));
  const W = Math.max(920, padX * 2 + (maxCol + 1) * boxW + maxCol * colGap);
  const H = Math.max(250, padY * 2 + maxRows * rowStep);
  state.flowBaseW = W;
  state.flowBaseH = H;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  if (statsEl) statsEl.textContent = `(${nodes.length} flows, ${edges.length} arrows · click any node to attach/switch processes · drag to pan)`;

  const pos = {};
  for (const [cStr, list] of Object.entries(byCol)) {
    const c = Number(cStr);
    const x = padX + c * (boxW + colGap);
    const colH = H - padY * 2;
    const stepY = colH / list.length;
    list.forEach((n, idx) => {
      pos[n] = { x, y: padY + idx * stepY + (stepY - boxH) / 2 };
    });
  }

  const colourFor = (n) => {
    const r = roleOf[n];
    if (r === 'recovered') return { fill: '#e6f5ee', stroke: '#146947', ink: '#0e4c33' };
    if (r === 'loss') return { fill: '#fbeae8', stroke: '#a72f10', ink: '#7e210a' };
    if (r === 'handoff') return { fill: '#eef1f4', stroke: '#6e7781', ink: '#3d4650' };
    return { fill: '#eaf3fb', stroke: '#005ea2', ink: '#004274' };
  };

  let out = `<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="#6b7c8d"/></marker></defs>`;
  for (const e of edges) {
    const a = pos[e.Input_FlowID];
    const b = pos[e.Output_FlowID];
    if (!a || !b) continue;
    const x1 = a.x + boxW;
    const y1 = a.y + boxH / 2;
    const x2 = b.x - 2;
    const y2 = b.y + boxH / 2;
    const mx = (x1 + x2) / 2;
    const tip = `${e.Input_FlowID} → ${e.Output_FlowID} (${e.process || 'process'}${e.carrier_system ? ' · ' + e.carrier_system : ''})`;
    out += `<path d="M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}" fill="none" stroke="#8596a6" stroke-width="1.6" marker-end="url(#arr)"><title>${esc(tip)}</title></path>`;
  }
  for (const n of nodes) {
    const p = pos[n];
    const c = colourFor(n);
    const label = n.length > 24 ? n.slice(0, 23) + '…' : n;
    const m = metaOf[n];
    const isSel = state.selectedFlowNode === n;
    const tip = m
      ? `${n} · role: ${m.role || 'intermediate'}${m.process ? ' · ' + m.process : ''}${m.carrier_system ? ' · Metal Wheel: ' + m.carrier_system : ''} (click to inspect)`
      : `${n} (entry inflow — click to inspect)`;
    const halo = isSel
      ? `<rect x="${p.x - 4}" y="${p.y - 4}" width="${boxW + 8}" height="${boxH + 8}" rx="9" fill="none" stroke="#005ea2" stroke-width="2" stroke-dasharray="4 3"/>`
      : '';
    out += `<g class="flow-node ${isSel ? 'selected' : ''}" data-node="${esc(n)}"><title>${esc(tip)}</title>${halo}` +
      `<rect x="${p.x}" y="${p.y}" width="${boxW}" height="${boxH}" rx="6" fill="${c.fill}" stroke="${c.stroke}" stroke-width="${isSel ? '2.5' : '1.5'}"/>` +
      `<text x="${p.x + boxW / 2}" y="${p.y + 21}" text-anchor="middle" fill="${c.ink}" font-size="12" font-weight="700" font-family="Luciole, sans-serif">${esc(label)}</text></g>`;
  }
  svg.innerHTML = out;

  // Render quick-select node pills below the viewport
  const pillBar = $('#wiz-node-pills');
  if (pillBar) {
    const dotFor = (n) => {
      const r = roleOf[n];
      if (r === 'recovered') return 'dot-green';
      if (r === 'loss') return 'dot-red';
      if (r === 'handoff') return 'dot-grey';
      return 'dot-blue';
    };
    pillBar.innerHTML =
      `<span class="muted" style="font-weight:700;">Highlight flow:</span>` +
      nodes
        .map(
          (n) =>
            `<button type="button" class="node-pill ${state.selectedFlowNode === n ? 'active' : ''}" data-node="${esc(n)}"><i class="dot ${dotFor(n)}"></i>${esc(n)}</button>`
        )
        .join('');
  }

  renderFlowGraphSanity();
  if (autoFit) {
    fitFlowToViewport();
  } else {
    applyFlowZoom(state.flowZoom);
  }
}

function evaluateFlowGraph() {
  const rows = state.wizardProcs || [];
  const issues = [];
  const edges = rows.filter((r) => String(r.Input_FlowID || '').trim() && String(r.Output_FlowID || '').trim());
  const incomplete = rows.length - edges.length;
  if (!edges.length) {
    issues.push('Add at least one process arrow (Input Flow → Output Flow).');
    return { ok: false, issues, summary: 'Empty flowsheet' };
  }
  if (incomplete > 0) issues.push(`${incomplete} incomplete row(s) missing Input or Output Flow ID.`);

  const nodes = new Set();
  const outMap = {};
  const inDeg = {};
  const roleOf = {};
  for (const e of edges) {
    const u = e.Input_FlowID.trim();
    const v = e.Output_FlowID.trim();
    nodes.add(u);
    nodes.add(v);
    outMap[u] = outMap[u] || [];
    outMap[u].push(v);
    inDeg[u] = inDeg[u] || 0;
    inDeg[v] = (inDeg[v] || 0) + 1;
    if (e.role) roleOf[v] = e.role;
    if (u === v) issues.push(`Self-loop detected on ${u}.`);
  }

  // Kahn's topological sort to detect cycles
  const deg = { ...inDeg };
  const q = [...nodes].filter((n) => (deg[n] || 0) === 0);
  let visited = 0;
  while (q.length) {
    const cur = q.shift();
    visited += 1;
    for (const nxt of outMap[cur] || []) {
      deg[nxt] -= 1;
      if (deg[nxt] === 0) q.push(nxt);
    }
  }
  if (visited < nodes.size) {
    const cyc = [...nodes].filter((n) => (deg[n] || 0) > 0).slice(0, 4);
    issues.push(`Cycle detected involving: ${cyc.join(', ')} (recovery networks must be acyclic).`);
  }

  const entries = [...nodes].filter((n) => (inDeg[n] || 0) === 0);
  const sinks = [...nodes].filter((n) => !(outMap[n] || []).length);

  // Reachability from entry node(s)
  const reach = new Set(entries);
  const rq = [...entries];
  while (rq.length) {
    const cur = rq.shift();
    for (const nxt of outMap[cur] || []) {
      if (!reach.has(nxt)) {
        reach.add(nxt);
        rq.push(nxt);
      }
    }
  }
  const unreachable = [...nodes].filter((n) => !reach.has(n));
  if (unreachable.length) {
    issues.push(`Disconnected flow(s) unreachable from entry: ${unreachable.slice(0, 4).join(', ')}.`);
  }

  // Step 2 entry alignment check
  const step2Entry = state.wizardInspect?.summary?.inflow_flow_id || state.wizardAnalysis?.inflow_flow_id || '';
  if (step2Entry && !nodes.has(step2Entry)) {
    issues.push(`Step 2 entry flow "${step2Entry}" is not present as an Input Flow in this network.`);
  }

  // Dead-end intermediates (tagged intermediate with 0 outgoing arrows)
  const deadInter = sinks.filter((n) => roleOf[n] === 'intermediate');
  if (deadInter.length) {
    issues.push(`Dead-end intermediate flow(s) with no downstream process: ${deadInter.slice(0, 4).join(', ')} (click node to attach a process or change role).`);
  }

  const nRec = sinks.filter((n) => roleOf[n] === 'recovered').length;
  const nLoss = sinks.filter((n) => roleOf[n] === 'loss').length;
  const nHand = sinks.filter((n) => roleOf[n] === 'handoff').length;
  if (nRec === 0 && nHand === 0) {
    issues.push('No terminal flow is marked as "recovered" or "handoff".');
  }
  if (nLoss === 0) {
    issues.push('No terminal flow is marked as "loss" (recommended so unrecovered fractions close mass balance).');
  }

  const summary = `Flowsheet connected & acyclic · ${entries.length} entry, ${nRec} recovered, ${nLoss} loss${nHand ? `, ${nHand} handoff` : ''} (${nodes.size} flows, ${edges.length} arrows)`;
  return { ok: issues.length === 0, issues, summary };
}

function renderFlowGraphSanity() {
  const bar = $('#wiz-graph-sanity');
  if (!bar) return;
  const g = evaluateFlowGraph();
  bar.classList.toggle('warn', !g.ok);
  if (g.ok) {
    bar.innerHTML = `<strong>✓ ${esc(g.summary)}</strong>`;
  } else {
    bar.innerHTML = `<strong>⚠ Flowsheet checks (${g.issues.length}):</strong> ${g.issues.map(esc).join(' · ')}`;
  }
}

/* ======================================================================
   PHASE C: STEP 2 MATERIAL-MIX COVERAGE & STEP 3 NODE INSPECTOR
   ====================================================================== */

function renderMaterialAnalysisHTML(analysis) {
  if (!analysis || !analysis.total_materials) return '';
  const grpRows = (analysis.groups || [])
    .map((g) => {
      const tag = g.is_metal ? 'Metal' : 'Non-metal';
      const pills = (g.materials || [])
        .map((m) =>
          m.db_tc_count > 0
            ? `<span class="badge badge-ok" title="${esc(m.display_name)} · canonical: ${esc(m.canonical_resource)} (${m.match_level} match)">✓ ${esc(m.raw_name)} (${m.db_tc_count} TCs)</span>`
            : `<span class="badge badge-warn" title="No matching TCs in Common DB yet — fill in Tab 3 or add to Tab 4">New: ${esc(m.raw_name)}</span>`
        )
        .join(' ');
      return `<div class="mat-group-row"><span class="mat-group-name">${esc(g.material_group)} <span class="muted small">(${tag})</span></span><div>${pills}</div></div>`;
    })
    .join('');

  const altNote = (analysis.alternative_routes || []).length
    ? `<p class="small muted" style="margin:8px 0 0;"><strong>Competing technologies detected in DB:</strong> ${(analysis.alternative_routes || [])
        .map((r) => `${esc(r.canonical_resource)} (${r.options.map((o) => esc(o.display_name)).join(' vs ')})`)
        .join(' · ')} — switch or branch them by clicking nodes in Step 3.</p>`
    : '';

  return `
    <div class="analysis-box">
      <div class="analysis-head">
        <strong>Detected Material Mix &amp; Common DB Coverage (Metals First)</strong>
        <button type="button" class="btn btn-success btn-sm btn-apply-smart-flow">✨ Apply Recommended Flowsheet &amp; Go to Step 3 →</button>
      </div>
      <div class="kpi-strip" style="margin-bottom:8px;">
        <div class="kpi"><div class="kpi-label">Metals Covered in DB</div><div class="kpi-val" style="color:${analysis.metals_covered === analysis.metals_total ? '#146947' : '#b36b00'}">${analysis.metals_covered} / ${analysis.metals_total} (${analysis.metals_coverage_pct}%)</div></div>
        <div class="kpi"><div class="kpi-label">All Materials in DB</div><div class="kpi-val">${analysis.total_covered} / ${analysis.total_materials} (${analysis.db_coverage_pct}%)</div></div>
        <div class="kpi"><div class="kpi-label">Suggested Process Arrows</div><div class="kpi-val">${(analysis.suggested_processes || []).length}</div></div>
        <div class="kpi"><div class="kpi-label">Alternative Tech Routes</div><div class="kpi-val">${(analysis.alternative_routes || []).length}</div></div>
      </div>
      <div>${grpRows}</div>
      ${altNote}
    </div>
  `;
}

function _uniqueFlowName(base) {
  const used = new Set();
  for (const r of state.wizardProcs) {
    if (r.Input_FlowID) used.add(r.Input_FlowID);
    if (r.Output_FlowID) used.add(r.Output_FlowID);
  }
  if (!used.has(base)) return base;
  let k = 2;
  while (used.has(`${base}_${k}`)) k += 1;
  return `${base}_${k}`;
}

function selectFlowNode(nodeId) {
  state.selectedFlowNode = nodeId;
  const outgoing = state.wizardProcs.filter((r) => r.Input_FlowID === nodeId);
  state.niMode = outgoing.length > 0 ? 'route' : 'attach';
  renderFlowPreview(false);
  renderNodeInspector();
}

function setNodeInspectorMode(mode) {
  state.niMode = mode;
  $$('#ni-mode-tabs .subtab').forEach((b) => b.classList.toggle('active', b.dataset.nimode === mode));
  $('#ni-pane-attach').classList.toggle('hidden', mode !== 'attach');
  $('#ni-pane-route').classList.toggle('hidden', mode !== 'route');
  $('#ni-pane-custom').classList.toggle('hidden', mode !== 'custom');
}

function renderNodeInspector() {
  const panel = $('#node-inspector');
  const node = state.selectedFlowNode;
  if (!panel) return;
  const allNodes = new Set();
  for (const r of state.wizardProcs) {
    if (r.Input_FlowID) allNodes.add(r.Input_FlowID);
    if (r.Output_FlowID) allNodes.add(r.Output_FlowID);
  }
  if (!node || !allNodes.has(node)) {
    panel.classList.add('hidden');
    return;
  }

  const incoming = state.wizardProcs.filter((r) => r.Output_FlowID === node);
  const outgoing = state.wizardProcs.filter((r) => r.Input_FlowID === node);
  const role = incoming[0]?.role || 'entry inflow';

  $('#ni-node-name').textContent = node;
  $('#ni-node-role').textContent = role;
  $('#ni-node-outgoing').textContent = outgoing.length
    ? `${outgoing.length} outgoing arrow(s): ${[...new Set(outgoing.map((o) => `${o.process}${o.technology ? ' (' + o.technology + ')' : ''}`))].join(', ')}`
    : 'Terminal / leaf flow (0 outgoing arrows — ready to attach a downstream process)';
  $('#ni-attach-src').textContent = node;

  // Populate layers / roles / carriers dropdowns
  const layers = state.app?.vocabularies?.keyed_at || ['product', 'component', 'material', 'element'];
  const roles = state.app?.vocabularies?.roles || ['intermediate', 'recovered', 'loss', 'handoff'];
  const carriers = [''].concat(state.app?.vocabularies?.carrier_systems || []);
  const defLayer = state.wizardAnalysis?.layer || 'material';

  $('#ni-db-keyed').innerHTML = layers
    .map((l) => `<option value="${esc(l)}" ${l === defLayer ? 'selected' : ''}>${esc(l)}</option>`)
    .join('');
  $('#ni-cust-keyed').innerHTML = layers
    .map((l) => `<option value="${esc(l)}" ${l === defLayer ? 'selected' : ''}>${esc(l)}</option>`)
    .join('');
  $('#ni-cust-role').innerHTML = roles
    .map((rl) => `<option value="${esc(rl)}" ${rl === 'recovered' ? 'selected' : ''}>${esc(rl)}</option>`)
    .join('');
  $('#ni-cust-carrier').innerHTML = carriers
    .map((c) => `<option value="${esc(c)}">${esc(c || '— none —')}</option>`)
    .join('');

  // Populate Mode 1 (Attach Predefined DB Process) dropdown
  const recIds = new Set(state.wizardAnalysis?.recommended_process_ids || []);
  const recProcs = state.processCatalog.filter((p) => recIds.has(p.process_id));
  const otherProcs = state.processCatalog.filter((p) => !recIds.has(p.process_id));
  const fmtProcOpt = (p) =>
    `<option value="${esc(p.process_id)}">${esc(p.display_name)}${p.carrier_system ? ' · ' + esc(p.carrier_system) : ''} (${p.tc_count} TCs)</option>`;
  let attachOpts = '';
  if (recProcs.length) {
    attachOpts += `<optgroup label="✨ Recommended for Your Material Mix">${recProcs.map(fmtProcOpt).join('')}</optgroup>`;
  }
  attachOpts += `<optgroup label="All Predefined Processes (processes.csv)">${otherProcs.map(fmtProcOpt).join('')}</optgroup>`;
  $('#ni-db-proc').innerHTML = attachOpts;
  renderAttachOutputsPreview();

  // Populate Mode 2 (Switch or Branch Alternative Route)
  const curProcs = outgoing.map((o) => {
    const pSlug = String(o.process || '').toLowerCase();
    const tSlug = String(o.technology || '').toLowerCase();
    return state.processCatalog.find(
      (c) =>
        c.process.toLowerCase() === pSlug &&
        (!tSlug || c.technology.toLowerCase() === tSlug)
    );
  }).filter(Boolean);
  const curCarrierSet = new Set(outgoing.map((o) => o.carrier_system).filter(Boolean));
  const directAltIds = new Set();
  for (const cp of curProcs) {
    for (const aid of cp.alternatives || []) directAltIds.add(aid);
  }
  for (const p of state.processCatalog) {
    if (p.carrier_system && curCarrierSet.has(p.carrier_system)) {
      if (!curProcs.some((c) => c.process_id === p.process_id)) directAltIds.add(p.process_id);
    }
  }
  const directAlts = state.processCatalog.filter((p) => directAltIds.has(p.process_id));
  const otherAlts = state.processCatalog.filter((p) => !directAltIds.has(p.process_id));
  let altOpts = '';
  if (directAlts.length) {
    altOpts += `<optgroup label="Direct Competing Technologies in DB">${directAlts.map(fmtProcOpt).join('')}</optgroup>`;
  }
  altOpts += `<optgroup label="All Processes in Common Database">${otherAlts.map(fmtProcOpt).join('')}</optgroup>`;
  $('#ni-alt-proc').innerHTML = altOpts;
  $('#ni-route-current').textContent = outgoing.length
    ? `Current outgoing route from ${node}: ${[...new Set(outgoing.map((o) => `${o.process} (${o.technology || 'standard'})${o.carrier_system ? ' · ' + o.carrier_system : ''}`))].join(' | ')}`
    : `${node} currently has no outgoing arrows yet — use "1. Attach Predefined Process" or "+ Add Parallel Alternative Route" to start a route from it.`;
  $('#btn-ni-replace').disabled = outgoing.length === 0;
  updateAltRouteMeta();

  // Populate Mode 3 (Create Custom Process) defaults cleanly whenever selected node changes
  const cleanNode = node.replace(/[^A-Za-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'F';
  if (panel.dataset.lastNode !== node || !$('#ni-cust-out-main').value.trim()) {
    $('#ni-cust-out-main').value = _uniqueFlowName(`${cleanNode}_recovered`);
    $('#ni-cust-out-loss').value = _uniqueFlowName(`${cleanNode}_loss`);
    panel.dataset.lastNode = node;
  }
  const isPrivateScope = $('input[name="wiz-scope"]:checked')?.value === 'private';
  const targetDbText = isPrivateScope && !state.app?.public_only
    ? 'Private Local Database (data/raw/database_local/processes.csv)'
    : 'Public Common Database (data/database/processes.csv)';
  $('#ni-cust-save-db-label').innerHTML = `Also save new process to <code>${esc(targetDbText)}</code>`;

  setNodeInspectorMode(state.niMode);
  panel.classList.remove('hidden');
}

function renderAttachOutputsPreview() {
  const pid = $('#ni-db-proc').value;
  const proc = state.processCatalog.find((p) => p.process_id === pid);
  const meta = $('#ni-db-proc-meta');
  const box = $('#ni-db-outputs');
  if (!proc || !box) return;

  meta.textContent = `Process: ${proc.process}${proc.technology ? ' · Tech: ' + proc.technology : ''}${proc.carrier_system ? ' · Metal Wheel: ' + proc.carrier_system : ''} · ${proc.tc_count} non-placeholder TC(s) in DB`;
  if (proc.default_keyed_at && Array.from($('#ni-db-keyed').options).some((o) => o.value === proc.default_keyed_at)) {
    $('#ni-db-keyed').value = proc.default_keyed_at;
  }

  const roles = state.app?.vocabularies?.roles || ['intermediate', 'recovered', 'loss', 'handoff'];
  const outs = proc.typical_outputs?.length
    ? proc.typical_outputs.slice(0, 4)
    : [
        { output_stream: proc.process || 'recovered', output_role: 'recovered' },
        { output_stream: 'loss', output_role: 'loss' },
      ];
  const prefix = (state.selectedFlowNode || 'F').replace(/^F\d*[_-]*/i, '').slice(0, 14) || 'out';
  box.innerHTML = outs
    .map((o, i) => {
      const suggested = _uniqueFlowName(`F_${prefix}_${o.output_stream}`.replace(/[^A-Za-z0-9_-]+/g, '_'));
      return `
        <div class="ni-out-row" data-out-idx="${i}">
          <input type="text" class="ni-out-flow" value="${esc(suggested)}" />
          <select class="ni-out-role">${roles
            .map((rl) => `<option value="${esc(rl)}" ${rl === o.output_role ? 'selected' : ''}>${esc(rl)}</option>`)
            .join('')}</select>
          <label class="check-row small"><input type="checkbox" class="ni-out-use" checked /> Add</label>
        </div>`;
    })
    .join('');
}

function updateAltRouteMeta() {
  const pid = $('#ni-alt-proc').value;
  const proc = state.processCatalog.find((p) => p.process_id === pid);
  const meta = $('#ni-alt-proc-meta');
  if (!proc || !meta) return;
  meta.textContent = `${proc.process} (${proc.technology || 'standard'})${proc.carrier_system ? ' · ' + proc.carrier_system : ''} · ${proc.tc_count} TC(s) in Common DB`;
  $('#ni-branch-prefix').placeholder = proc.technology || proc.process || 'alt_route';
}

function attachDBProcessToNode() {
  const node = state.selectedFlowNode;
  const pid = $('#ni-db-proc').value;
  const proc = state.processCatalog.find((p) => p.process_id === pid);
  if (!node || !proc) return;
  const keyedAt = $('#ni-db-keyed').value || proc.default_keyed_at || 'material';
  const rowsToAdd = [];
  $$('#ni-db-outputs .ni-out-row').forEach((rowEl) => {
    if (!rowEl.querySelector('.ni-out-use')?.checked) return;
    const outFlow = rowEl.querySelector('.ni-out-flow')?.value.trim();
    const role = rowEl.querySelector('.ni-out-role')?.value || 'recovered';
    if (!outFlow) return;
    rowsToAdd.push({
      Input_FlowID: node,
      Output_FlowID: outFlow,
      process: proc.process,
      technology: proc.technology,
      keyed_at: keyedAt,
      role,
      carrier_system: proc.carrier_system || '',
    });
  });
  if (!rowsToAdd.length) {
    toast('Select at least one output arrow to attach.', 'err');
    return;
  }
  pushWizardProcUndo();
  state.wizardProcs.push(...rowsToAdd);
  renderProcessTable();
  renderFlowPreview(false);
  renderNodeInspector();
  toast(`Attached ${proc.display_name} to ${node} (+${rowsToAdd.length} arrows)`, 'ok');
}

function replaceRouteOnNode() {
  const node = state.selectedFlowNode;
  const pid = $('#ni-alt-proc').value;
  const proc = state.processCatalog.find((p) => p.process_id === pid);
  if (!node || !proc) return;
  const hasTargets = state.wizardProcs.some((r) => r.Input_FlowID === node);
  if (!hasTargets) {
    toast(`No outgoing arrows from ${node} to replace.`, 'err');
    return;
  }
  pushWizardProcUndo();
  let updated = 0;
  state.wizardProcs.forEach((r) => {
    if (r.Input_FlowID === node) {
      r.process = proc.process;
      r.technology = proc.technology;
      r.carrier_system = proc.carrier_system || '';
      updated += 1;
    }
  });
  renderProcessTable();
  renderFlowPreview(false);
  renderNodeInspector();
  toast(`Switched ${node} (${updated} arrows) to ${proc.display_name}`, 'ok');
}

function branchRouteOnNode() {
  const node = state.selectedFlowNode;
  const pid = $('#ni-alt-proc').value;
  const proc = state.processCatalog.find((p) => p.process_id === pid);
  if (!node || !proc) return;
  pushWizardProcUndo();
  const suffixRaw = $('#ni-branch-prefix').value.trim() || proc.technology || proc.process || 'alt';
  const suffix = suffixRaw.replace(/[^A-Za-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
  const branchFlow = _uniqueFlowName(`${node}_${suffix}`);
  const layer = state.wizardAnalysis?.layer || proc.default_keyed_at || 'material';

  // 1. Split arrow from `node` to parallel intermediate branch
  state.wizardProcs.push({
    Input_FlowID: node,
    Output_FlowID: branchFlow,
    process: 'route_split',
    technology: 'allocation',
    keyed_at: 'component',
    role: 'intermediate',
    carrier_system: '',
  });
  // 2. Downstream arrows for the alternative process
  const outs = proc.typical_outputs?.length
    ? proc.typical_outputs.slice(0, 2)
    : [
        { output_stream: 'recovered', output_role: 'recovered' },
        { output_stream: 'loss', output_role: 'loss' },
      ];
  for (const o of outs) {
    state.wizardProcs.push({
      Input_FlowID: branchFlow,
      Output_FlowID: _uniqueFlowName(`${branchFlow}_${o.output_stream}`.replace(/[^A-Za-z0-9_-]+/g, '_')),
      process: proc.process,
      technology: proc.technology,
      keyed_at: layer,
      role: o.output_role || 'recovered',
      carrier_system: proc.carrier_system || '',
    });
  }
  $('#ni-branch-prefix').value = '';
  state.selectedFlowNode = branchFlow;
  renderProcessTable();
  renderFlowPreview(false);
  renderNodeInspector();
  toast(`Added parallel branch ${branchFlow} using ${proc.display_name}`, 'ok');
}

async function addCustomProcessToNode() {
  const node = state.selectedFlowNode;
  if (!node) return;
  const procName = $('#ni-cust-proc').value.trim();
  const tech = $('#ni-cust-tech').value.trim();
  const disp = $('#ni-cust-disp').value.trim();
  const carrier = $('#ni-cust-carrier').value;
  const keyedAt = $('#ni-cust-keyed').value || 'material';
  const outMain = $('#ni-cust-out-main').value.trim();
  const outRole = $('#ni-cust-role').value || 'recovered';
  const outLoss = $('#ni-cust-out-loss').value.trim();
  const saveToDb = $('#ni-cust-save-db').checked;

  if (!procName || !disp || !outMain) {
    toast('Enter Process Name, Display Name, and Main Output Flow.', 'err');
    return;
  }

  let savedDbMsg = '';
  if (saveToDb) {
    const isPrivate = $('input[name="wiz-scope"]:checked')?.value === 'private';
    const scope = isPrivate && !state.app?.public_only ? 'local' : 'public';
    const rolesList = [outRole];
    if (outLoss && !rolesList.includes('loss')) rolesList.push('loss');
    try {
      const res = await api('/api/database/row', {
        method: 'POST',
        body: JSON.stringify({
          table: 'processes',
          scope,
          mode: 'add',
          row: {
            process: procName,
            technology: tech,
            display_name: disp,
            carrier_system: carrier,
            default_keyed_at: keyedAt,
            default_input_layer: 'component',
            output_roles: rolesList.join('; '),
            notes: 'Added via New Study Wizard Node Inspector',
          },
        }),
      });
      savedDbMsg = ` · Saved ${res.row.process_id} to ${scope} processes.csv`;
      await refreshProcessCatalog();
    } catch (err) {
      // If it already exists in processes.csv, still attach cleanly to the flowsheet with a helpful note
      if (!String(err.message).toLowerCase().includes('already exists')) {
        toast(`Could not save to processes.csv: ${err.message}`, 'err');
        return;
      }
      savedDbMsg = ' · Already in processes.csv (attached to flowsheet)';
    }
  }

  pushWizardProcUndo();
  state.wizardProcs.push({
    Input_FlowID: node,
    Output_FlowID: outMain,
    process: procName,
    technology: tech,
    keyed_at: keyedAt,
    role: outRole,
    carrier_system: carrier,
  });
  if (outLoss) {
    state.wizardProcs.push({
      Input_FlowID: node,
      Output_FlowID: outLoss,
      process: procName,
      technology: tech,
      keyed_at: keyedAt,
      role: 'loss',
      carrier_system: carrier,
    });
  }

  $('#ni-cust-proc').value = '';
  $('#ni-cust-tech').value = '';
  $('#ni-cust-disp').value = '';
  $('#ni-cust-out-main').value = '';
  $('#ni-cust-out-loss').value = '';
  renderProcessTable();
  renderFlowPreview(false);
  renderNodeInspector();
  toast(`Added custom process "${disp}" to ${node}${savedDbMsg}`, 'ok');
}

async function inspectUploadedCSVs() {
  const box = $('#csv-inspect-result');
  box.classList.remove('hidden', 'ok', 'err');
  box.textContent = 'Checking CSV format and mass closure…';
  try {
    const data = await api('/api/wizard/inspect-upload', {
      method: 'POST',
      body: JSON.stringify({
        inputs_csv: $('#txt-inputs-csv').value,
        composition_csv: $('#txt-comp-csv').value,
      }),
    });
    state.wizardInspect = data;
    if (!data.ok) {
      box.classList.add('err');
      box.innerHTML = `<strong>Please fix these CSV issues:</strong><ul>${data.errors.map((e) => `<li>${esc(e)}</li>`).join('')}</ul>`;
      return;
    }
    const s = data.summary;
    state.wizardAnalysis = data.analysis || null;
    if (state.wizardAnalysis) refreshWizardTemplateDropdown();
    box.classList.add('ok');
    box.innerHTML = `
      <strong>CSV Check Passed!</strong>
      <div class="kpi-strip" style="margin-top:8px;">
        <div class="kpi"><div class="kpi-label">Entry Flow</div><div class="kpi-val">${esc(s.inflow_flow_id)}</div></div>
        <div class="kpi"><div class="kpi-label">Years (${s.years.length})</div><div class="kpi-val">${esc(s.years[0])}–${esc(s.years[s.years.length - 1])}</div></div>
        <div class="kpi"><div class="kpi-label">Products / Unit</div><div class="kpi-val">${s.products.length} · ${esc(s.unit)}</div></div>
        <div class="kpi"><div class="kpi-label">Deepest Layer</div><div class="kpi-val">${esc(s.deepest_layer)}</div></div>
      </div>
      <div class="small muted">Components: ${esc(s.components.join(', ') || '—')} | Materials: ${esc(s.materials.join(', ') || '—')}</div>
      ${data.warnings.length ? `<div class="alert alert-warn" style="margin-top:8px;">${data.warnings.map(esc).join('<br>')}</div>` : ''}
      ${renderMaterialAnalysisHTML(state.wizardAnalysis)}
    `;
    const applyBtn = box.querySelector('.btn-apply-smart-flow');
    if (applyBtn) applyBtn.onclick = () => applyRecommendedFlowsheet(true);
    // Align first process inflow if user used standard demo
    if (s.inflow_flow_id && state.wizardProcs.length) {
      const oldEntry = state.wizardProcs[0].Input_FlowID;
      if (oldEntry && oldEntry !== s.inflow_flow_id) {
        state.wizardProcs.forEach((p) => {
          if (p.Input_FlowID === oldEntry) p.Input_FlowID = s.inflow_flow_id;
        });
        renderProcessTable();
      }
    }
  } catch (err) {
    box.classList.add('err');
    box.textContent = err.message;
  }
}

async function inspectUpstream() {
  const box = $('#upstream-inspect-result');
  box.classList.remove('hidden', 'ok', 'err');
  box.textContent = 'Checking upstream folder…';
  try {
    const data = await api('/api/wizard/inspect-upstream', {
      method: 'POST',
      body: JSON.stringify({
        upstream_root: $('#wiz-up-root').value,
        upstream_dir: $('#wiz-up-dir').value,
        scenario: $('#wiz-up-scenario').value,
        flow: $('#wiz-up-flow').value,
        inflow_flow_id: $('#wiz-up-inflow').value,
        child_layer: $('#wiz-up-child').value,
      }),
    });
    box.classList.add(data.ok ? 'ok' : 'err');
    if (!data.ok) {
      box.innerHTML = `<strong>Folder check failed:</strong> ${esc((data.errors || []).join('; '))}`;
    } else {
      state.wizardAnalysis = data.analysis || null;
      if (state.wizardAnalysis) refreshWizardTemplateDropdown();
      box.innerHTML = `<strong>Upstream Folder Ready!</strong> Found <code>${data.npy_count}</code> .npy arrays at <code>${esc(data.resolved_path)}</code>.<br><span class="small muted">Flows: ${esc((data.flows || []).join(', '))} | Years: ${esc((data.years || []).join(', '))}</span>${renderMaterialAnalysisHTML(state.wizardAnalysis)}`;
      const applyBtn = box.querySelector('.btn-apply-smart-flow');
      if (applyBtn) applyBtn.onclick = () => applyRecommendedFlowsheet(true);
    }
  } catch (err) {
    box.classList.add('err');
    box.textContent = err.message;
  }
}

function renderWizardSummary() {
  const isPrivate = $('input[name="wiz-scope"]:checked')?.value === 'private';
  const sid = $('#wiz-study-id').value.trim();
  const folder = isPrivate ? `data/raw/${sid || '<study_id>'}` : `data/${sid || '<study_id>'}`;
  const procs = state.wizardProcs.filter((r) => r.Input_FlowID && r.Output_FlowID);
  const mwLinks = procs.filter((r) => r.carrier_system).length;
  $('#wiz-review-summary').innerHTML = `
    <div class="kpi"><div class="kpi-label">Study ID</div><div class="kpi-val">${esc(sid || '(not set yet)')}</div></div>
    <div class="kpi"><div class="kpi-label">Folder &amp; Privacy</div><div class="kpi-val" style="font-size:14px;">${esc(folder)} (${isPrivate ? 'Private' : 'Public'})</div></div>
    <div class="kpi"><div class="kpi-label">Input Tier</div><div class="kpi-val">${state.wizardTier === 'local' ? 'Tier A (CSVs)' : 'Tier B (.npy)'}</div></div>
    <div class="kpi"><div class="kpi-label">Process Arrows / MW Links</div><div class="kpi-val">${procs.length} / ${mwLinks}</div></div>
  `;

  // Pre-flight readiness checklist with 1-click jumps to fix anything missing
  const hasInputs = state.wizardTier === 'local'
    ? Boolean($('#txt-inputs-csv').value.trim() && $('#txt-comp-csv').value.trim())
    : Boolean($('#wiz-up-dir').value.trim());
  const graph = evaluateFlowGraph();
  const checks = [
    { ok: Boolean(sid), label: sid ? `Study ID "${sid}"` : 'Study ID missing', step: 1 },
    { ok: hasInputs, label: hasInputs ? 'Inflow & composition inputs provided' : 'Inflows / composition missing', step: 2 },
    { ok: graph.ok, label: graph.ok ? 'Process network connected & acyclic' : `Process network has ${graph.issues.length} alert(s)`, step: 3 },
  ];
  const rBox = $('#wiz-readiness');
  if (rBox) {
    rBox.innerHTML =
      `<strong class="small">Pre-Flight Checklist:</strong>` +
      checks
        .map((c) =>
          c.ok
            ? `<span class="readiness-item"><span class="badge badge-ok">✓</span> ${esc(c.label)}</span>`
            : `<span class="readiness-item"><span class="badge badge-warn">!</span> ${esc(c.label)} <button type="button" class="link-btn btn-jump-step" data-step="${c.step}">Fix in Step ${c.step}</button></span>`
        )
        .join('');
    rBox.querySelectorAll('.btn-jump-step').forEach((b) => {
      b.onclick = () => setWizardStep(Number(b.dataset.step));
    });
  }
}

async function submitNewStudy() {
  const btn = $('#btn-create-study');
  const box = $('#wiz-create-result');
  btn.disabled = true;
  box.classList.add('hidden');
  try {
    const isPrivate = $('input[name="wiz-scope"]:checked')?.value === 'private';
    const payload = {
      study_id: $('#wiz-study-id').value.trim(),
      combine_title: $('#wiz-title').value.trim(),
      description: $('#wiz-desc').value.trim(),
      is_private: isPrivate,
      overwrite: $('#wiz-overwrite').checked,
      include_improved: $('#wiz-improved').checked,
      improvement_start: $('#wiz-imp-start').value,
      improvement_end: $('#wiz-imp-end').value,
      input_mode: state.wizardTier,
      inputs_csv: $('#txt-inputs-csv').value,
      composition_csv: $('#txt-comp-csv').value,
      upstream_dir: $('#wiz-up-dir').value.trim(),
      scenario: $('#wiz-up-scenario').value.trim(),
      product: $('#wiz-up-product').value.trim(),
      flow: $('#wiz-up-flow').value.trim(),
      inflow_flow_id: $('#wiz-up-inflow').value.trim(),
      child_layer: $('#wiz-up-child').value,
      processes: state.wizardProcs,
      auto_fill_db: $('#wiz-autofill').checked,
      use_metal_wheel: $('#wiz-metalwheel').checked,
      years: $('#wiz-years').value.trim(),
      resources: $('#wiz-resources').value.trim(),
    };

    const res = await api('/api/wizard/create', { method: 'POST', body: JSON.stringify(payload) });
    await loadState();
    $('#tc-study').value = res.study_id;
    $('#run-study').value = res.study_id;
    $('#res-study').value = res.study_id;
    updateRunStudyMeta();

    const fillTC = res.fill_summary?.TCs || { filled: 0, missing: res.blank_rows_remaining };
    box.className = 'result-banner';
    box.innerHTML = `
      <strong>Study <code>${esc(res.study_id)}</code> created and registered!</strong>
      <p style="margin:6px 0 10px;">
        Folder: <code>${esc(res.data_folder)}</code> (${esc(res.scope)}) ·
        Generated <strong>${res.rows_generated}</strong> TC rows ·
        Auto-filled from DB: <strong>${fillTC.filled}</strong> ·
        Remaining blank rows to fill: <strong>${res.blank_rows_remaining}</strong>
      </p>
      ${res.validation_errors?.length ? `<div class="alert alert-warn"><strong>Next items to complete in TC Editor:</strong><ul>${res.validation_errors.slice(0, 4).map((e) => `<li>${esc(e)}</li>`).join('')}</ul></div>` : '<span class="badge badge-ok">Validation check clean — ready to run!</span>'}
      <div class="action-row">
        <button class="btn btn-primary btn-sm" id="wiz-go-tcs">Open in TC Editor →</button>
        <button class="btn btn-success btn-sm" id="wiz-go-run">Go to Run Pipeline →</button>
        <button class="btn btn-outline btn-sm" id="wiz-open-xlsx">Open case.xlsx in Excel</button>
      </div>
    `;
    $('#wiz-go-tcs').onclick = () => { state.tcData = null; state.tcDirtyRows = new Set(); switchTab('tcs'); };
    $('#wiz-go-run').onclick = () => switchTab('run');
    $('#wiz-open-xlsx').onclick = () => openLocalPath(`${res.data_folder}/input_data/case.xlsx`);
    toast(`Created study ${res.study_id}`, 'ok');
  } catch (err) {
    box.className = 'result-banner err';
    box.innerHTML = `<strong>Could not create study:</strong> ${esc(err.message)}`;
    toast(err.message, 'err');
  } finally {
    btn.disabled = false;
  }
}

/* ======================================================================
   TAB 2: RUN PIPELINE
   ====================================================================== */

async function saveRunSettings() {
  try {
    state.app = await api('/api/settings', {
      method: 'POST',
      body: JSON.stringify({
        'run.study': $('#run-study').value,
        'run.years': $('#run-years').value.trim(),
        'run.working_unit': $('#run-unit').value,
        'data.draws': Number($('#run-draws').value),
        'monte_carlo.memory_budget_gb': Number($('#run-ram').value),
        'monte_carlo.sum_to_one': $('#run-sumrule').value,
        'figures.metal_wheel': $('#run-metal-wheel') ? $('#run-metal-wheel').checked : true,
      }),
    });
    setRunSettingsDirty(false);
    populateStudyDropdowns();
    toast('Saved active settings into params.xlsx', 'ok');
    return true;
  } catch (err) {
    toast(err.message, 'err');
    return false;
  }
}

async function startStage(stage) {
  if (state.runSettingsDirty && stage !== '99') {
    if (confirm('You changed settings above (study, years, unit, draws, or RAM) that are not yet saved to params.xlsx.\n\nSave settings to params.xlsx before running?')) {
      const saved = await saveRunSettings();
      if (!saved) return;
    }
  }
  const study = $('#run-study').value;
  const draws = Number($('#run-draws').value) || 10000;
  $('#job-log').textContent = '';
  $('#job-highlights').classList.add('hidden');
  state.jobLineCursor = 0;

  const mwStage01 = Boolean($('#run-stage01-mw')?.checked) && (stage === '01' || stage === 'all');
  try {
    const job = await api('/api/run', {
      method: 'POST',
      body: JSON.stringify({
        stage,
        study,
        draws: stage === '04' || stage === 'all' ? draws : null,
        fill_db: mwStage01,
        metal_wheel_tcs: mwStage01,
        code_only: stage === '99',
      }),
    });
    state.activeJobId = job.job_id;
    updateJobUI(job);
    clearInterval(state.jobTimer);
    state.jobTimer = setInterval(pollJob, 700);
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function pollJob() {
  if (!state.activeJobId) return;
  try {
    const job = await api(`/api/jobs/${state.activeJobId}?since=${state.jobLineCursor}`);
    updateJobUI(job);
    if (job.status !== 'running') {
      clearInterval(state.jobTimer);
      state.jobTimer = null;
      await loadState();
      if (job.status === 'done') toast(`Stage ${job.stage} completed cleanly!`, 'ok');
      else if (job.status === 'failed') toast(`Stage ${job.stage} stopped with errors`, 'err');
    }
  } catch (err) {
    clearInterval(state.jobTimer);
  }
}

function updateJobUI(job) {
  const badge = $('#job-status-badge');
  badge.textContent = job.status.toUpperCase();
  badge.className = `badge ${
    job.status === 'done' ? 'badge-ok' :
    job.status === 'failed' ? 'badge-err' :
    job.status === 'running' ? 'badge-running' : 'badge-idle'
  }`;
  $('#job-elapsed').textContent = `Elapsed: ${job.elapsed_s}s`;
  $('#btn-cancel-job').classList.toggle('hidden', job.status !== 'running');

  if (job.lines && job.lines.length) {
    const logEl = $('#job-log');
    logEl.textContent += (logEl.textContent ? '\n' : '') + job.lines.join('\n');
    logEl.scrollTop = logEl.scrollHeight;
    state.jobLineCursor = job.total_lines;
  }

  const hl = $('#job-highlights');
  const chips = [];
  if (job.errors?.length) chips.push(`<span class="badge badge-err">${job.errors.length} Error(s)</span>`);
  if (job.warnings?.length) chips.push(`<span class="badge badge-warn">${job.warnings.length} Warning(s)</span>`);
  if (job.written?.length) chips.push(`<span class="badge badge-info">${job.written.length} Output(s) written</span>`);
  if (job.status === 'done' && ['03', '04', '05', 'all'].includes(job.stage)) {
    chips.push(`<button type="button" class="btn btn-success btn-xs" id="btn-job-view-results">View Results &amp; Figures →</button>`);
  }
  if (chips.length) {
    hl.innerHTML = chips.join(' ');
    hl.classList.remove('hidden');
    const viewBtn = $('#btn-job-view-results');
    if (viewBtn) {
      viewBtn.onclick = () => {
        if (job.study) {
          $('#res-study').value = job.study;
          syncSubCaseDropdown('#res-study', '#res-case-wrap', '#res-case');
        }
        switchTab('results');
      };
    }
  }
}

/* ======================================================================
   TAB 3: TRANSFER COEFFICIENT EDITOR (Draft Guard + Sync + Conflict)
   ====================================================================== */

const TC_EDIT_COLS = ['value', 'value_min', 'value_max', 'is_residual', 'tc_type', 'source'];

function activeTCCaseFolder() {
  const wrap = $('#tc-case-wrap');
  if (wrap && !wrap.classList.contains('hidden') && $('#tc-case')?.value) {
    return $('#tc-case').value;
  }
  const sid = $('#tc-study').value;
  const st = (state.app?.studies || []).find((s) => s.study_id === sid);
  return st ? st.primary_folder : '';
}

function normalizeTCField(row, col) {
  if (col === 'is_residual') return row._is_residual ? '1' : '';
  return String(row[col] ?? '').trim();
}

function captureTCBaseline(rows) {
  state.tcBaseline = (rows || []).map((r) => {
    const snap = {};
    for (const c of TC_EDIT_COLS) snap[c] = normalizeTCField(r, c);
    return snap;
  });
  state.tcDirtyRows = new Set();
  updateTCDraftBar();
}

function checkTCRowDirty(idx) {
  const cur = state.tcData?.rows?.[idx];
  const base = state.tcBaseline?.[idx];
  if (!cur || !base) return false;
  return TC_EDIT_COLS.some((c) => normalizeTCField(cur, c) !== base[c]);
}

function updateTCDraftBar() {
  const count = state.tcDirtyRows.size;
  const bar = $('#tc-draft-bar');
  if (!bar) return;
  bar.classList.toggle('hidden', count === 0);
  const label = count === 1 ? '1 unsaved row change' : `${count} unsaved row changes`;
  $('#tc-draft-count').textContent = label;
}

function syncTCDirtyRow(idx) {
  const dirty = checkTCRowDirty(idx);
  if (dirty) state.tcDirtyRows.add(idx);
  else state.tcDirtyRows.delete(idx);
  const tr = $(`#tc-table tbody tr[data-ridx="${idx}"]`);
  if (tr) tr.classList.toggle('row-dirty', dirty);
  updateTCDraftBar();
}

function guardTCDirty(actionDesc = 'switch away') {
  if (state.tcDirtyRows.size === 0) return true;
  const n = state.tcDirtyRows.size;
  return confirm(`You have ${n} unsaved transfer coefficient row change(s). Discard draft and ${actionDesc}?`);
}

function updateTCHistoryBadge(count) {
  const el = $('#tc-history-badge');
  if (el) el.textContent = String(count ?? 0);
}

async function loadTCs(skipGuard = false) {
  if (!skipGuard && !guardTCDirty('reload from disk')) {
    if (state.tcLastStudy) {
      $('#tc-study').value = state.tcLastStudy;
      syncSubCaseDropdown('#tc-study', '#tc-case-wrap', '#tc-case');
    }
    if (state.tcLastCase && $('#tc-case')) $('#tc-case').value = state.tcLastCase;
    if (state.tcLastSheet) $('#tc-sheet').value = state.tcLastSheet;
    return;
  }
  const folder = activeTCCaseFolder();
  const sheet = $('#tc-sheet').value;
  if (!folder) return;
  try {
    state.tcData = await api(`/api/tcs?case=${encodeURIComponent(folder)}&sheet=${encodeURIComponent(sheet)}`);
    state.tcLastStudy = $('#tc-study').value;
    state.tcLastCase = folder;
    state.tcLastSheet = sheet;
    captureTCBaseline(state.tcData.rows || []);
    updateTCHistoryBadge(state.tcData.history_count || 0);
    renderTCEditor();
  } catch (err) {
    toast(err.message, 'err');
  }
}

function recomputeTCStats() {
  if (!state.tcData?.rows) return;
  const rows = state.tcData.rows;
  const gKey = (r) => `${r.Input_FlowID}|${r.Input_layer}|${r.Input_layer_key}|${r.TC_target_layer}|${r.TC_target_key}`;
  const groups = new Map();
  rows.forEach((r) => {
    const k = gKey(r);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(r);
  });
  let unbalanced = 0;
  for (const peers of groups.values()) {
    const total = peers.reduce((acc, r) => acc + (parseFloat(r.value) || 0), 0);
    const ok = Math.abs(total - 1.0) <= 1e-4;
    if (!ok) unbalanced += 1;
    peers.forEach((r) => {
      r._group_sum = Math.round(total * 1e6) / 1e6;
      r._group_ok = ok;
    });
  }
  state.tcData.stats.blank_rows = rows.filter((r) => r._blank).length;
  state.tcData.stats.residual_rows = rows.filter((r) => r._is_residual).length;
  state.tcData.stats.unbalanced_groups = unbalanced;
  state.tcData.stats.total_groups = groups.size;
}

async function promoteTCRowToDB(idx) {
  const row = state.tcData?.rows?.[idx];
  if (!row) return;
  const sid = $('#tc-study').value;
  const st = (state.app?.studies || []).find((s) => s.study_id === sid);
  const scope = st?.scope === 'private' && !state.app?.public_only ? 'local' : 'public';
  const outStream = String(row.Output_FlowID || '')
    .replace(/^F\d*[_-]*/i, '')
    .trim() || row.Output_FlowID;
  const prefill = {
    process: row.process || '',
    technology: row.technology || '',
    input_layer: row.Input_layer || 'component',
    input_key: row.Input_layer_key || '*',
    target_layer: row.TC_target_layer || 'material',
    target_key: row.TC_target_key || '',
    output_role: row._output_role || 'recovered',
    output_stream: outStream,
    tc_type: row.tc_type || (row._output_role === 'loss' ? 'loss' : 'recovery'),
    period: state.tcData.sheet === 'TCs_improved' ? 'improved' : 'current',
    variant: row.variant || '',
    is_residual: row._is_residual ? '1' : '',
    value: row.value || '',
    value_min: row.value_min || '',
    value_max: row.value_max || '',
    source_origin: row.source_origin || 'peer_reviewed_literature',
    source: row.source || '',
    origin_case: (state.tcData.case || '').split('/').pop() || '',
    origin_input_flow: row.Input_FlowID || '',
    origin_output_flow: row.Output_FlowID || '',
  };
  $('#db-scope').value = scope;
  $('#db-table').value = 'transfer_coefficients';
  state.dbOriginFilter = '';
  switchTab('database');
  await loadDatabase();
  openDBEditor('add', prefill);
  toast(`Pre-filled new Common DB TC from ${row.TC_target_key} (${row.Input_FlowID} → ${row.Output_FlowID}) — review & save`, 'ok');
}

function renderTCEditor() {
  const d = state.tcData;
  const tbody = $('#tc-table tbody');
  if (!d || !d.exists) {
    $('#tc-stats').innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="12" class="muted">Sheet <code>${esc(d?.sheet || 'TCs')}</code> does not exist in this study.</td></tr>`;
    updateTCDraftBar();
    return;
  }

  const st = d.stats;
  $('#tc-stats').innerHTML = `
    <div class="kpi"><div class="kpi-label">Total TC Rows</div><div class="kpi-val">${st.total_rows}</div></div>
    <div class="kpi"><div class="kpi-label">Blank Rows</div><div class="kpi-val" style="color:${st.blank_rows ? '#b36b00' : '#146947'}">${st.blank_rows}</div></div>
    <div class="kpi"><div class="kpi-label">Unbalanced Groups</div><div class="kpi-val" style="color:${st.unbalanced_groups ? '#a72f10' : '#146947'}">${st.unbalanced_groups} / ${st.total_groups}</div></div>
    <div class="kpi"><div class="kpi-label">Auto-Residual / Mirror</div><div class="kpi-val">${st.residual_rows} grey · ${st.auto_mirror_rows} mirror</div></div>
  `;

  const mw = $('#tc-mw-banner');
  if (d.mw_warnings?.length) {
    mw.innerHTML = `<strong>UNEP Metal Wheel Alerts (${d.mw_warnings.length}):</strong><ul>${d.mw_warnings.slice(0, 6).map((w) => `<li>${esc(w)}</li>`).join('')}</ul>`;
    mw.classList.remove('hidden');
  } else {
    mw.classList.add('hidden');
  }

  const filter = $('#tc-filter').value;
  const q = $('#tc-search').value.trim().toLowerCase();
  const tcTypes = [''].concat(state.app?.vocabularies?.tc_types || ['recovery', 'retention', 'routing', 'loss']);

  const filtered = d.rows.map((r, idx) => ({ r, idx })).filter(({ r }) => {
    if (filter === 'blank' && !r._blank) return false;
    if (filter === 'unbalanced' && r._group_ok) return false;
    if (filter === 'residual' && !r._is_residual && !r._auto_mirror) return false;
    if (q) {
      const hay = `${r.Input_FlowID} ${r.Output_FlowID} ${r.Input_layer_key} ${r.TC_target_key} ${r.source} ${r.process}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  tbody.innerHTML = filtered
    .map(({ r, idx }) => {
      const classes = [];
      if (r._is_residual) classes.push('row-residual');
      else if (r._blank) classes.push('row-blank');
      if (state.tcDirtyRows.has(idx)) classes.push('row-dirty');
      const sumBadge = r._group_ok
        ? `<span class="badge badge-ok">${r._group_sum?.toFixed(3)}</span>`
        : `<span class="badge badge-err">${r._group_sum !== null ? r._group_sum.toFixed(3) : '?'}</span>`;
      const provCls = `prov-${r.source_origin || 'pure_estimate'}`;
      return `
        <tr class="${classes.join(' ')}" data-ridx="${idx}">
          <td class="muted">${r._row}</td>
          <td><strong>${esc(r.Input_FlowID)}</strong> → ${esc(r.Output_FlowID)}<br><span class="small muted">${esc(r.Input_layer_key || '*')}</span></td>
          <td><strong>${esc(r.TC_target_key)}</strong><br><span class="small muted">${esc(r.TC_target_layer)}</span></td>
          <td style="width:74px;"><input type="text" data-tcol="value" value="${esc(r.value)}" /></td>
          <td style="width:120px;"><input type="text" class="${r._is_residual ? 'auto-input' : ''}" data-tcol="value_min" value="${esc(r.value_min)}" ${r._is_residual ? 'readonly' : ''} /></td>
          <td style="width:120px;"><input type="text" class="${r._is_residual ? 'auto-input' : ''}" data-tcol="value_max" value="${esc(r.value_max)}" ${r._is_residual ? 'readonly' : ''} /></td>
          <td style="text-align:center;"><input type="checkbox" data-tcol="is_residual" ${r._is_residual ? 'checked' : ''} title="Check to derive automatically as 1 - sum(other outputs)" /></td>
          <td>${sumBadge}${r._auto_mirror ? '<br><span class="small muted">auto mirror</span>' : ''}</td>
          <td><select data-tcol="tc_type">${tcTypes.map((t) => `<option value="${esc(t)}" ${t === r.tc_type ? 'selected' : ''}>${esc(t || '—')}</option>`).join('')}</select></td>
          <td><span class="badge ${provCls}">${esc(r.source_origin || 'estimate')}</span></td>
          <td style="min-width:170px;"><input type="text" data-tcol="source" value="${esc(r.source || '')}" placeholder="Source / basis" /></td>
          <td><button type="button" class="btn btn-outline btn-xs btn-tc-promote" data-ridx="${idx}" title="Promote this TC row to the Common Database (Tab 4)">↑ DB</button></td>
        </tr>`;
    })
    .join('');
  updateTCDraftBar();
}

async function saveTCChanges(force = false) {
  if (!state.tcData || !state.tcData.exists) return;
  try {
    state.tcData = await api('/api/tcs/save', {
      method: 'POST',
      body: JSON.stringify({
        case: state.tcData.case,
        sheet: state.tcData.sheet,
        columns: state.tcData.columns,
        rows: state.tcData.rows,
        expected_mtime: state.tcData.file_mtime || '',
        force,
      }),
    });
    captureTCBaseline(state.tcData.rows || []);
    updateTCHistoryBadge(state.tcData.history_count || 0);
    renderTCEditor();
    const sum = state.tcData.diff_summary ? ` (${state.tcData.diff_summary})` : '';
    toast(`Saved TCs to case.xlsx${sum} · Automatic backup created`, 'ok');
  } catch (err) {
    if (err.status === 409 && err.data?.conflict) {
      openConflictModal(err.message, {
        onReload: () => loadTCs(true),
        onOverwrite: () => saveTCChanges(true),
      });
      return;
    }
    toast(err.message, 'err');
  }
}

async function autofillTCsFromDB(force = false) {
  const folder = activeTCCaseFolder();
  if (!folder) return;
  if (!force && !guardTCDirty('run DB auto-fill')) return;
  try {
    state.tcData = await api('/api/tcs/autofill', {
      method: 'POST',
      body: JSON.stringify({
        case: folder,
        metal_wheel_zeros: true,
        metal_wheel_tcs: true,
        expected_mtime: state.tcData?.file_mtime || '',
        force,
      }),
    });
    captureTCBaseline(state.tcData.rows || []);
    updateTCHistoryBadge(state.tcData.history_count || 0);
    renderTCEditor();
    const s = state.tcData.autofill_summary?.TCs;
    toast(s ? `Filled ${s.filled} row(s) from DB (${s.missing} remaining blank) · Backup saved` : 'Auto-fill completed', 'ok');
  } catch (err) {
    if (err.status === 409 && err.data?.conflict) {
      openConflictModal(err.message, {
        onReload: () => loadTCs(true),
        onOverwrite: () => autofillTCsFromDB(true),
      });
      return;
    }
    toast(err.message, 'err');
  }
}

/* ======================================================================
   TAB 4: COMMON DATABASE & METAL WHEEL (Validated Edit & Append)
   ====================================================================== */

function updateDBHistoryBadge(count) {
  state.dbHistoryCount = count ?? 0;
  const el = $('#db-history-badge');
  if (el) el.textContent = String(state.dbHistoryCount);
}

function updateDBPolicyUI() {
  const schema = state.dbSchema;
  if (!schema) return;
  const isLocked = Boolean(schema.read_only_default) && !state.dbExpertUnlock;
  const addBtn = $('#btn-db-add');
  addBtn.textContent = `+ Add ${schema.singular || 'Row'}`;
  addBtn.disabled = isLocked;
  addBtn.title = isLocked ? 'Enable "Unlock Expert Editing" below to add entries to metal_wheel.csv' : '';

  const bar = $('#db-policy-bar');
  bar.classList.toggle('policy-locked', isLocked);
  const badge = $('#db-policy-badge');
  if (schema.read_only_default) {
    badge.textContent = state.dbExpertUnlock ? 'Expert Unlocked' : 'Read-Only Reference';
    badge.className = `badge ${state.dbExpertUnlock ? 'badge-warn' : 'badge-idle'}`;
  } else if (schema.protect_rawclic) {
    badge.textContent = 'RAWCLICMaterials Protected';
    badge.className = 'badge badge-info';
  } else {
    badge.textContent = 'Validated Edit & Append';
    badge.className = 'badge badge-ok';
  }
  $('#db-policy-note').textContent = schema.policy_note || '';

  const unlockWrap = $('#db-mw-unlock-wrap');
  unlockWrap.classList.toggle('hidden', !schema.read_only_default);
  $('#db-mw-unlock').checked = state.dbExpertUnlock;
}

async function loadDatabase() {
  const table = $('#db-table').value;
  const scope = $('#db-scope').value;
  const q = $('#db-search').value.trim();
  const origin = table === 'transfer_coefficients' ? state.dbOriginFilter : '';

  const limit = Number($('#db-limit')?.value) || 250;

  try {
    const data = await api(
      `/api/database?table=${encodeURIComponent(table)}&scope=${encodeURIComponent(scope)}&q=${encodeURIComponent(q)}&origin=${encodeURIComponent(origin)}&limit=${limit}`
    );

    state.dbMtime = data.file_mtime || '';
    state.dbMtimeStr = data.file_mtime_str || '';
    state.dbSchema = data.schema || null;
    state.dbRows = data.rows || [];
    updateDBHistoryBadge(data.history_count || 0);
    updateDBPolicyUI();

    const syncNote = state.dbMtimeStr ? ` · Synced ${state.dbMtimeStr}` : '';
    $('#db-count-label').textContent = `Showing ${data.rows.length} of ${data.filtered} matching rows (${data.total} total in ${table})${syncNote}.`;

    // Provenance filter pills for transfer_coefficients
    const pillRow = $('#db-origin-pills');
    const counts = data.origin_counts || {};
    if (table === 'transfer_coefficients' && Object.keys(counts).length) {
      pillRow.classList.remove('hidden');
      pillRow.innerHTML =
        `<button class="chip ${!state.dbOriginFilter ? 'active' : ''}" data-orig="">All (${data.total})</button>` +
        Object.entries(counts)
          .map(([k, n]) => `<button class="chip prov-${esc(k)} ${state.dbOriginFilter === k ? 'active' : ''}" data-orig="${esc(k)}">${esc(k)} (${n})</button>`)
          .join('');
    } else {
      pillRow.classList.add('hidden');
    }

    let cols = data.columns || [];
    if (table === 'transfer_coefficients') {
      const preferred = ['tc_id', 'process', 'technology', 'target_key', 'output_stream', 'tc_type', 'value', 'value_min', 'value_max', 'source_origin', 'source', 'estimation_method'];
      cols = preferred.filter((c) => cols.includes(c));
    }
    const isLocked = Boolean(state.dbSchema?.read_only_default) && !state.dbExpertUnlock;
    const tbl = $('#db-viewer-table');
    tbl.querySelector('thead').innerHTML = `<tr><th class="db-action-col">Action</th>${cols.map((c) => `<th>${esc(c)}</th>`).join('')}</tr>`;
    if (!state.dbRows.length) {
      tbl.querySelector('tbody').innerHTML = `<tr><td colspan="${cols.length + 1}" class="muted">No matching rows in <code>${esc(table)}</code> (${esc(scope)}). Click <strong>+ Add ${esc(state.dbSchema?.singular || 'Row')}</strong> above to add one.</td></tr>`;
      return;
    }
    tbl.querySelector('tbody').innerHTML = state.dbRows
      .map((row, idx) => {
        const orig = row.source_origin;
        const rowStyle = orig && state.app?.vocabularies?.source_origin_styles?.[orig]
          ? `style="background:${state.app.vocabularies.source_origin_styles[orig].color};"`
          : '';
        let actionCell;
        if (isLocked) {
          actionCell = `<span class="badge badge-idle" title="Enable Unlock Expert Editing to edit">Locked</span>`;
        } else if (row._protected) {
          actionCell = `<button type="button" class="btn btn-outline btn-xs btn-db-edit" data-ridx="${idx}" title="Protected RAWCLICMaterials row — edit local aliases or notes">Aliases</button>`;
        } else {
          actionCell = `<button type="button" class="btn btn-outline btn-xs btn-db-edit" data-ridx="${idx}">Edit</button>`;
        }
        return `<tr ${rowStyle}><td class="db-action-col">${actionCell}</td>${cols.map((c) => `<td class="db-cell" title="${esc(row[c])}">${esc(row[c])}</td>`).join('')}</tr>`;
      })
      .join('');
  } catch (err) {
    toast(err.message, 'err');
  }
}

function updateDBProvHint(originVal) {
  const box = $('#db-ed-prov-hint');
  if (!box) return;
  const styles = state.app?.vocabularies?.source_origin_styles || {};
  const info = styles[originVal];
  if (!info) {
    box.classList.add('hidden');
    return;
  }
  box.style.background = info.color;
  box.innerHTML = `<strong>${esc(originVal)}:</strong> ${esc(info.description)}`;
  box.classList.remove('hidden');
}

function syncTCResidualInputsInDrawer() {
  const form = $('#db-ed-form');
  const cb = form.querySelector('input[name="is_residual"]');
  if (!cb) return;
  const checked = cb.checked;
  for (const name of ['value_min', 'value_max']) {
    const inp = form.querySelector(`input[name="${name}"]`);
    if (!inp) continue;
    inp.readOnly = checked;
    inp.classList.toggle('auto-input', checked);
    if (checked) {
      inp.type = 'text';
      inp.value = 'auto (1 - others)';
    } else if (inp.value === 'auto (1 - others)') {
      inp.type = 'number';
      inp.value = '';
    } else {
      inp.type = 'number';
    }
  }
}

function openDBEditor(mode, row = null) {
  const schema = state.dbSchema;
  if (!schema) return;
  if (schema.read_only_default && !state.dbExpertUnlock) {
    toast('Enable "Unlock Expert Editing" first to modify metal_wheel.csv.', 'err');
    return;
  }

  const table = schema.table;
  const scope = $('#db-scope').value;
  const isProtected = Boolean(mode === 'edit' && row?._protected);
  state.dbEditCtx = {
    mode,
    table,
    scope,
    originalKey: mode === 'edit' ? (row?._pk || {}) : null,
    isProtected,
  };

  const pkLabel = mode === 'edit' && row?._pk ? ` · ${Object.values(row._pk).filter(Boolean).join(' / ')}` : '';
  $('#db-ed-title').textContent = mode === 'edit'
    ? (isProtected ? `Edit Aliases / Notes${pkLabel}` : `Edit ${schema.singular}${pkLabel}`)
    : `Add ${schema.singular}`;
  $('#db-ed-sub').textContent = `${scope === 'local' ? 'Private Local Overlay (data/raw/database_local/)' : 'Public Common Database (data/database/)'} · ${table}.csv`;

  const alertBox = $('#db-ed-alert');
  alertBox.classList.add('hidden');
  alertBox.textContent = '';

  const protBox = $('#db-ed-protected-note');
  if (isProtected) {
    protBox.innerHTML = `<span class="small"><strong>Protected RAWCLICMaterials entry:</strong> Sourced from <code>${esc(row.rawclic_materials_source)}</code>. Canonical material fields are locked read-only; you can edit <strong>Aliases</strong> and <strong>Notes</strong> below.</span>`;
    protBox.classList.remove('hidden');
  } else {
    protBox.classList.add('hidden');
  }

  // Optional Quick-Fill Process helper on transfer_coefficients
  const procHelper = $('#db-ed-proc-helper');
  const procPicker = $('#db-ed-proc-picker');
  if (table === 'transfer_coefficients' && (schema.process_choices || []).length) {
    procPicker.innerHTML =
      `<option value="">— Pick existing process to auto-fill process &amp; technology —</option>` +
      schema.process_choices
        .map((p) => `<option value="${esc(p.process_id)}">${esc(p.display_name || p.process_id)} (${esc(p.process_id)}${p.carrier_system ? ' · ' + p.carrier_system : ''})</option>`)
        .join('');
    procPicker.value = row?.process_id || '';
    procHelper.classList.remove('hidden');
  } else {
    procHelper.classList.add('hidden');
  }

  // Render schema-driven form fields
  const form = $('#db-ed-form');
  form.innerHTML = (schema.fields || [])
    .map((f) => {
      const hasPrefill = row && row[f.name] !== undefined && row[f.name] !== null && (mode === 'edit' || String(row[f.name]) !== '');
      const rawVal = hasPrefill ? row[f.name] : (f.default ?? '');
      const locked = Boolean(f.readonly_always) || (mode === 'edit' && Boolean(f.readonly_on_edit)) || (isProtected && Boolean(f.protected_lock));
      const reqMark = f.required && !locked ? ' *' : '';
      const spanCls = f.type === 'textarea' || f.type === 'checkbox' ? 'span-full' : '';
      let control = '';

      if (f.type === 'checkbox') {
        const checked = ['1', 'true', 'yes', 'y'].includes(String(rawVal).trim().toLowerCase());
        control = `<label class="check-row"><input type="checkbox" name="${esc(f.name)}" ${checked ? 'checked' : ''} ${locked ? 'disabled' : ''} /> <span>${esc(f.label)}</span></label>`;
        return `<div class="field ${spanCls}">${control}${f.hint ? `<small class="hint">${esc(f.hint)}</small>` : ''}</div>`;
      }

      if (f.type === 'select') {
        const opts = [...(f.options || [])];
        if (rawVal && !opts.includes(rawVal)) opts.push(rawVal);
        control = `<select name="${esc(f.name)}" ${locked ? 'disabled' : ''}>${opts
          .map((o) => `<option value="${esc(o)}" ${o === rawVal ? 'selected' : ''}>${esc(o || '— none —')}</option>`)
          .join('')}</select>`;
      } else if (f.type === 'textarea') {
        control = `<textarea name="${esc(f.name)}" rows="2" placeholder="${esc(f.placeholder || '')}" ${locked ? 'readonly' : ''}>${esc(rawVal)}</textarea>`;
      } else {
        const inpType = f.type === 'number' ? 'number' : 'text';
        const stepAttr = f.type === 'number' ? 'step="any"' : '';
        control = `<input type="${inpType}" ${stepAttr} name="${esc(f.name)}" value="${esc(rawVal)}" placeholder="${esc(f.placeholder || '')}" ${locked ? 'readonly' : ''} />`;
      }
      return `<div class="field ${spanCls}"><label>${esc(f.label)}${reqMark}</label>${control}${f.hint ? `<small class="hint">${esc(f.hint)}</small>` : ''}</div>`;
    })
    .join('');

  if (table === 'transfer_coefficients') {
    const origSel = form.querySelector('select[name="source_origin"]');
    if (origSel) {
      updateDBProvHint(origSel.value);
      origSel.onchange = () => updateDBProvHint(origSel.value);
    }
    const resCb = form.querySelector('input[name="is_residual"]');
    if (resCb) {
      resCb.onchange = syncTCResidualInputsInDrawer;
      syncTCResidualInputsInDrawer();
    }
  } else {
    $('#db-ed-prov-hint').classList.add('hidden');
  }

  // Delete button visible only on Edit mode for non-protected rows
  const delBtn = $('#btn-db-ed-delete');
  delBtn.classList.toggle('hidden', mode !== 'edit' || isProtected || !schema.allow_delete);

  $('#db-editor-backdrop').classList.remove('hidden');
}

function closeDBEditor() {
  state.dbEditCtx = null;
  $('#db-editor-backdrop').classList.add('hidden');
}

function collectDBEditorRow() {
  const schema = state.dbSchema;
  const form = $('#db-ed-form');
  const out = {};
  for (const f of schema?.fields || []) {
    const el = form.querySelector(`[name="${f.name}"]`);
    if (!el) continue;
    if (f.type === 'checkbox') {
      if (f.name === 'is_residual') out[f.name] = el.checked ? '1' : '';
      else out[f.name] = el.checked ? 'True' : 'False';
    } else {
      out[f.name] = String(el.value ?? '').trim();
    }
  }
  return out;
}

async function saveDBEditorRow(force = false) {
  const ctx = state.dbEditCtx;
  if (!ctx) return;
  const alertBox = $('#db-ed-alert');
  alertBox.classList.add('hidden');
  const rowPayload = collectDBEditorRow();

  try {
    const res = await api('/api/database/row', {
      method: 'POST',
      body: JSON.stringify({
        table: ctx.table,
        scope: ctx.scope,
        mode: ctx.mode,
        original_key: ctx.originalKey,
        row: rowPayload,
        expected_mtime: state.dbMtime,
        force,
        expert_unlock: state.dbExpertUnlock,
      }),
    });
    closeDBEditor();
    updateDBHistoryBadge(res.history_count || 0);
    await loadDatabase();
    if (ctx.table === 'studies' || ctx.table === 'metal_wheel') {
      await loadState();
    }
    const warnTxt = res.warnings?.length ? ` · Warning: ${res.warnings[0]}` : '';
    const verb = ctx.mode === 'edit' ? 'Updated' : 'Added';
    toast(`${verb} ${ctx.table} row & synced recovery_database.xlsx (backup saved)${warnTxt}`, res.warnings?.length ? '' : 'ok');
  } catch (err) {
    if (err.status === 409 && err.data?.conflict) {
      openConflictModal(err.message, {
        onReload: () => { closeDBEditor(); loadDatabase(); },
        onOverwrite: () => saveDBEditorRow(true),
      });
      return;
    }
    alertBox.className = 'alert alert-err';
    alertBox.innerHTML = esc(err.message).replace(/\n/g, '<br>');
    alertBox.classList.remove('hidden');
  }
}

async function deleteDBEditorRow(force = false) {
  const ctx = state.dbEditCtx;
  if (!ctx || ctx.mode !== 'edit' || !ctx.originalKey) return;
  const keyText = Object.values(ctx.originalKey).filter(Boolean).join(' / ');
  if (!force && !confirm(`Delete "${keyText}" from ${ctx.table}?\n\nAn automatic backup snapshot will be saved first so you can restore it anytime from Version History.`)) {
    return;
  }
  const alertBox = $('#db-ed-alert');
  alertBox.classList.add('hidden');

  try {
    const res = await api('/api/database/row/delete', {
      method: 'POST',
      body: JSON.stringify({
        table: ctx.table,
        scope: ctx.scope,
        row_key: ctx.originalKey,
        expected_mtime: state.dbMtime,
        force,
        expert_unlock: state.dbExpertUnlock,
      }),
    });
    closeDBEditor();
    updateDBHistoryBadge(res.history_count || 0);
    await loadDatabase();
    if (ctx.table === 'studies' || ctx.table === 'metal_wheel') {
      await loadState();
    }
    toast(`Deleted "${keyText}" from ${ctx.table} · Backup saved in Version History`, 'ok');
  } catch (err) {
    if (err.status === 409 && err.data?.conflict) {
      openConflictModal(err.message, {
        onReload: () => { closeDBEditor(); loadDatabase(); },
        onOverwrite: () => deleteDBEditorRow(true),
      });
      return;
    }
    alertBox.className = 'alert alert-err';
    alertBox.innerHTML = esc(err.message).replace(/\n/g, '<br>');
    alertBox.classList.remove('hidden');
  }
}

/* ======================================================================
   VERSION HISTORY DRAWER & EXTERNAL-EDIT CONFLICT MODAL
   ====================================================================== */

function openConflictModal(message, { onReload, onOverwrite }) {
  state.pendingConflict = { onReload, onOverwrite };
  $('#conflict-message').textContent = message;
  $('#conflict-modal').classList.remove('hidden');
}

function closeConflictModal() {
  state.pendingConflict = null;
  $('#conflict-modal').classList.add('hidden');
}

async function openHistoryDrawer(kind, target) {
  if (!target) {
    toast('Select a study or database scope first.', 'err');
    return;
  }
  state.historyCtx = { kind, target };
  $('#hist-target-label').textContent = 'Loading version history…';
  $('#hist-list').innerHTML = '<p class="muted">Loading snapshots…</p>';
  $('#history-backdrop').classList.remove('hidden');
  await refreshHistoryDrawer();
}

function closeHistoryDrawer() {
  state.historyCtx = null;
  $('#history-backdrop').classList.add('hidden');
}

async function refreshHistoryDrawer() {
  const ctx = state.historyCtx;
  if (!ctx) return;
  try {
    const data = await api(
      `/api/history?kind=${encodeURIComponent(ctx.kind)}&target=${encodeURIComponent(ctx.target)}`
    );
    $('#hist-target-label').textContent = data.target_label || ctx.target;
    if (ctx.kind === 'case') updateTCHistoryBadge(data.count || 0);
    if (ctx.kind === 'database') updateDBHistoryBadge(data.count || 0);

    const listEl = $('#hist-list');
    const snaps = data.snapshots || [];
    if (!snaps.length) {
      listEl.innerHTML = `
        <div class="snap-card">
          <div class="snap-label">No backups saved yet</div>
          <p class="small muted" style="margin:4px 0 0;">Click <strong>+ Save Checkpoint</strong> above to create a named restore point now, or save any edit in the editor to trigger an automatic backup.</p>
        </div>`;
      return;
    }

    listEl.innerHTML = snaps
      .map(
        (s) => `
        <div class="snap-card" data-snap-id="${esc(s.snapshot_id)}">
          <div class="snap-top">
            <span><strong>${esc(s.created_at)}</strong></span>
            <span>${esc(s.size_kb)} KB · ${(s.files || []).length} file(s)</span>
          </div>
          <div class="snap-label">${esc(s.label)}</div>
          ${s.summary ? `<div class="snap-meta"><span class="badge badge-info">${esc(s.summary)}</span></div>` : ''}
          <div class="snap-actions">
            <button type="button" class="btn btn-outline btn-xs btn-snap-preview" data-snap-id="${esc(s.snapshot_id)}">Preview Diff</button>
            <button type="button" class="btn btn-primary btn-xs btn-snap-restore" data-snap-id="${esc(s.snapshot_id)}" data-created="${esc(s.created_at)}">Restore This Version</button>
          </div>
          <div class="diff-box hidden" id="diff-${esc(s.snapshot_id)}"></div>
        </div>`
      )
      .join('');
  } catch (err) {
    $('#hist-list').innerHTML = `<div class="alert alert-warn">${esc(err.message)}</div>`;
  }
}

async function toggleSnapshotDiff(snapId, btnEl) {
  const ctx = state.historyCtx;
  if (!ctx) return;
  const box = document.getElementById(`diff-${snapId}`);
  if (!box) return;
  if (!box.classList.contains('hidden')) {
    box.classList.add('hidden');
    if (btnEl) btnEl.textContent = 'Preview Diff';
    return;
  }
  box.classList.remove('hidden');
  box.innerHTML = '<span class="muted">Comparing snapshot against current files on disk…</span>';
  if (btnEl) btnEl.textContent = 'Hide Diff';
  try {
    const diff = await api(
      `/api/history/preview?kind=${encodeURIComponent(ctx.kind)}&target=${encodeURIComponent(ctx.target)}&id=${encodeURIComponent(snapId)}`
    );
    if (!diff.has_changes) {
      box.innerHTML = '<span class="badge badge-ok">Identical to current files on disk</span>';
      return;
    }
    box.innerHTML = (diff.sections || [])
      .map((sec) => {
        const lines = (sec.details || [])
          .map((line) => {
            const cls = line.startsWith('+') ? 'diff-add' : line.startsWith('−') || line.startsWith('-') ? 'diff-rem' : 'diff-mod';
            return `<li class="${cls}">${esc(line)}</li>`;
          })
          .join('');
        return `<div class="diff-section-title">${esc(sec.name)} — <span class="muted">${esc(sec.summary)}</span></div><ul class="diff-lines">${lines}</ul>`;
      })
      .join('');
  } catch (err) {
    box.innerHTML = `<span style="color:var(--red);">${esc(err.message)}</span>`;
  }
}

async function restoreFromSnapshot(snapId, createdAt) {
  const ctx = state.historyCtx;
  if (!ctx) return;
  const ok = confirm(
    `Restore version from ${createdAt}?\n\nYour current files will be automatically backed up first so you can undo this restore anytime.`
  );
  if (!ok) return;
  try {
    await api('/api/history/restore', {
      method: 'POST',
      body: JSON.stringify({
        kind: ctx.kind,
        target: ctx.target,
        snapshot_id: snapId,
      }),
    });
    toast(`Restored snapshot from ${createdAt}! Previous state saved as a safety backup.`, 'ok');
    if (ctx.kind === 'case') await loadTCs(true);
    if (ctx.kind === 'database') await loadDatabase();
    await refreshHistoryDrawer();
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function createManualCheckpoint() {
  const ctx = state.historyCtx;
  if (!ctx) return;
  const input = $('#hist-checkpoint-label');
  const label = input.value.trim() || 'Manual checkpoint';
  try {
    await api('/api/history/snapshot', {
      method: 'POST',
      body: JSON.stringify({ kind: ctx.kind, target: ctx.target, label }),
    });
    input.value = '';
    toast(`Saved checkpoint "${label}"`, 'ok');
    await refreshHistoryDrawer();
  } catch (err) {
    toast(err.message, 'err');
  }
}

/* ======================================================================
   TAB 5: RESULTS & FIGURE GALLERY
   ====================================================================== */

async function loadResults() {
  const sid = $('#res-study').value;
  if (!sid) return;
  const wrap = $('#res-case-wrap');
  const subCase = wrap && !wrap.classList.contains('hidden') ? $('#res-case').value : '';
  try {
    const q = `study=${encodeURIComponent(sid)}${subCase ? `&case=${encodeURIComponent(subCase)}` : ''}`;
    state.resultsData = await api(`/api/results?${q}`);
    renderResults();
  } catch (err) {
    toast(err.message, 'err');
  }
}

function renderResults() {
  const d = state.resultsData;
  if (!d) return;
  const f = d.figures || { essential: [], deterministic: [], detail: [] };
  const totalFigs = f.essential.length + f.deterministic.length + f.detail.length;

  $('#res-kpis').innerHTML = `
    <div class="kpi"><div class="kpi-label">Case Folder</div><div class="kpi-val" style="font-size:14px;">${esc(d.case_folder)}</div></div>
    <div class="kpi"><div class="kpi-label">Results Workbook</div><div class="kpi-val">${d.has_workbook ? 'Ready (10 sheets)' : 'Not run yet'}</div></div>
    <div class="kpi"><div class="kpi-label">Essential / Det. / Detail</div><div class="kpi-val">${f.essential.length} / ${f.deterministic.length} / ${f.detail.length} PNGs</div></div>
    <div class="kpi"><div class="kpi-label">Total Figures</div><div class="kpi-val">${totalFigs}</div></div>
  `;

  renderFigureGallery();
  renderResultTable();
}

function renderFigureGallery() {
  const figs = state.resultsData?.figures?.[state.figGroup] || [];
  const grid = $('#fig-gallery');
  if (!figs.length) {
    grid.innerHTML = `<p class="muted">No figures in this category yet. Run Stage <code>03</code> (deterministic) and Stage <code>04</code> (Monte Carlo) on the Run Pipeline tab.</p>`;
    return;
  }
  grid.innerHTML = figs
    .map(
      (fg) => `
      <div class="fig-card" data-url="${esc(fg.url)}" data-title="${esc(fg.name)} (${esc(fg.mtime)})">
        <img src="${esc(fg.url)}&t=${Date.now()}" alt="${esc(fg.name)}" loading="lazy" />
        <div class="fig-meta"><strong>${esc(fg.stem)}</strong><span class="muted">${esc(fg.mtime)}</span></div>
      </div>`
    )
    .join('');
}

function renderResultTable() {
  const rows = state.resultsData?.tables?.[state.resSheet] || [];
  const tbl = $('#res-data-table');
  if (!rows.length) {
    tbl.querySelector('thead').innerHTML = '';
    tbl.querySelector('tbody').innerHTML = '<tr><td class="muted">No rows available for this sheet yet. Run Stage 04 to generate recovery_results.xlsx.</td></tr>';
    return;
  }
  const cols = Object.keys(rows[0]);
  tbl.querySelector('thead').innerHTML = `<tr>${cols.map((c) => `<th>${esc(c)}</th>`).join('')}</tr>`;
  tbl.querySelector('tbody').innerHTML = rows
    .map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c])}</td>`).join('')}</tr>`)
    .join('');
}

/* ======================================================================
   Event Wiring & Startup
   ====================================================================== */

function bindEvents() {
  // Top tabs & dismissible toast
  $$('.tab-btn').forEach((b) => (b.onclick = () => switchTab(b.dataset.tab)));
  $('#toast').onclick = () => $('#toast').classList.add('hidden');

  // Top bar buttons
  $('#btn-open-guide').onclick = () => openLocalPath('documentation/WEBAPP_USER_GUIDE.pdf');
  $('#btn-shutdown').onclick = async () => {
    if (!confirm('Stop the local RAWCLIC Web App server?')) return;
    await api('/api/shutdown', { method: 'POST' }).catch(() => {});
    document.body.innerHTML = '<div style="max-width:560px;margin:80px auto;text-align:center;font-family:Luciole,sans-serif;"><h2>RAWCLIC Recovery Model App Stopped</h2><p>You can close this browser tab now. Double-click <code>Launch_Recovery_Model.command</code> anytime to start again.</p></div>';
  };

  // Wizard stepper & scope cards
  $$('.step-pill').forEach((b) => (b.onclick = () => setWizardStep(Number(b.dataset.step))));
  $('#wiz-next-1').onclick = () => setWizardStep(2);
  $('#wiz-back-2').onclick = () => setWizardStep(1);
  $('#wiz-next-2').onclick = () => setWizardStep(3);
  $('#wiz-back-3').onclick = () => setWizardStep(2);
  $('#wiz-next-3').onclick = () => setWizardStep(4);
  $('#wiz-back-4').onclick = () => setWizardStep(3);

  $$('input[name="wiz-scope"]').forEach((r) => {
    r.onchange = () => {
      $('#scope-card-private').classList.toggle('selected', r.value === 'private' && r.checked);
      $('#scope-card-public').classList.toggle('selected', r.value === 'public' && r.checked);
    };
  });

  $('#wiz-improved').onchange = () => {
    $$('.wiz-ramp-field').forEach((el) => el.classList.toggle('hidden', !$('#wiz-improved').checked));
  };

  $$('.seg-btn').forEach((btn) => {
    btn.onclick = () => {
      state.wizardTier = btn.dataset.tier;
      $$('.seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
      $('#wiz-tier-local').classList.toggle('hidden', state.wizardTier !== 'local');
      $('#wiz-tier-upstream').classList.toggle('hidden', state.wizardTier !== 'upstream');
    };
  });

  const wireFileInput = (fileSel, txtSel) => {
    $(fileSel).onchange = (ev) => {
      const f = ev.target.files?.[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        $(txtSel).value = String(reader.result || '');
        toast(`Loaded ${f.name}`, 'ok');
      };
      reader.readAsText(f);
    };
  };
  wireFileInput('#file-inputs-csv', '#txt-inputs-csv');
  wireFileInput('#file-comp-csv', '#txt-comp-csv');

  $('#btn-dl-inputs-tpl').onclick = () => {
    downloadTextFile(
      'inputs_template.csv',
      'Year,Stock/Flow ID,Substance_main_parent,Value,Unit\n2025,F1_collected,MyProduct,1000,t\n2030,F1_collected,MyProduct,1200,t\n'
    );
    toast('Downloaded inputs_template.csv', 'ok');
  };
  $('#btn-dl-comp-tpl').onclick = () => {
    downloadTextFile(
      'composition_template.csv',
      'Stock/ID,Layer 1,Layer 2,Layer 3,Layer 4,Value\nF1_collected,MyProduct,Frame,Steel,,0.60\nF1_collected,MyProduct,Wiring,Copper,,0.25\nF1_collected,MyProduct,Housing,Aluminium,,0.15\n'
    );
    toast('Downloaded composition_template.csv', 'ok');
  };
  $('#btn-load-demo-csv').onclick = () => {
    $('#txt-inputs-csv').value = state.sampleInputs;
    $('#txt-comp-csv').value = state.sampleComp;
    if (!$('#wiz-study-id').value.trim()) {
      $('#wiz-study-id').value = 'demo_appliance';
      $('#wiz-title').value = 'Demo Appliance Recovery Study';
    }
    inspectUploadedCSVs();
  };
  $('#btn-inspect-csv').onclick = inspectUploadedCSVs;
  $('#btn-inspect-upstream').onclick = inspectUpstream;

  $('#btn-apply-template').onclick = () => { applySelectedTemplate(); fitFlowToViewport(); };
  $('#btn-flow-zoom-in').onclick = () => applyFlowZoom(state.flowZoom + 0.2);
  $('#btn-flow-zoom-out').onclick = () => applyFlowZoom(state.flowZoom - 0.2);
  $('#btn-flow-fit').onclick = fitFlowToViewport;
  $('#btn-flow-reset').onclick = () => applyFlowZoom(1.0);
  $('#btn-flow-fullscreen').onclick = () => {
    state.flowFullscreen = !state.flowFullscreen;
    $('#flow-preview-wrap').classList.toggle('fullscreen', state.flowFullscreen);
    $('#btn-flow-fullscreen').textContent = state.flowFullscreen ? '✕ Exit Full Screen' : '⛶ Full Screen';
    setTimeout(fitFlowToViewport, 30);
  };

  // Drag-to-pan, click-to-select node, and Ctrl/Cmd+Wheel zoom on the flowsheet viewport
  const vp = $('#wiz-flow-viewport');
  let dragStart = null;
  let dragMoved = false;
  vp.addEventListener('mousedown', (ev) => {
    if (ev.button !== 0) return;
    dragStart = { x: ev.clientX, y: ev.clientY, left: vp.scrollLeft, top: vp.scrollTop };
    dragMoved = false;
    vp.classList.add('dragging');
  });
  window.addEventListener('mousemove', (ev) => {
    if (!dragStart) return;
    const dx = ev.clientX - dragStart.x;
    const dy = ev.clientY - dragStart.y;
    if (Math.hypot(dx, dy) > 5) dragMoved = true;
    vp.scrollLeft = dragStart.left - dx;
    vp.scrollTop = dragStart.top - dy;
  });
  window.addEventListener('mouseup', () => {
    if (!dragStart) return;
    dragStart = null;
    vp.classList.remove('dragging');
  });
  $('#wiz-flow-svg').addEventListener('click', (ev) => {
    if (dragMoved) return;
    const nodeEl = ev.target.closest('.flow-node');
    if (!nodeEl || !nodeEl.dataset.node) return;
    selectFlowNode(nodeEl.dataset.node);
  });
  $('#wiz-node-pills').addEventListener('click', (ev) => {
    const pill = ev.target.closest('.node-pill');
    if (!pill || !pill.dataset.node) return;
    selectFlowNode(pill.dataset.node);
  });
  $('#btn-ni-close').onclick = () => {
    state.selectedFlowNode = null;
    renderFlowPreview(false);
    renderNodeInspector();
  };
  $('#ni-mode-tabs').addEventListener('click', (ev) => {
    const btn = ev.target.closest('.subtab');
    if (!btn || !btn.dataset.nimode) return;
    setNodeInspectorMode(btn.dataset.nimode);
  });
  $('#ni-db-proc').onchange = renderAttachOutputsPreview;
  $('#ni-alt-proc').onchange = updateAltRouteMeta;
  $('#btn-ni-attach').onclick = attachDBProcessToNode;
  $('#btn-ni-replace').onclick = replaceRouteOnNode;
  $('#btn-ni-branch').onclick = branchRouteOnNode;
  $('#btn-ni-custom-add').onclick = addCustomProcessToNode;
  vp.addEventListener('wheel', (ev) => {
    if (!ev.ctrlKey && !ev.metaKey) return;
    ev.preventDefault();
    const step = ev.deltaY < 0 ? 0.15 : -0.15;
    applyFlowZoom(state.flowZoom + step);
  }, { passive: false });
  $('#btn-wiz-undo').onclick = undoWizardProc;
  $('#btn-add-proc-row').onclick = () => {
    pushWizardProcUndo();
    const entry = state.wizardInspect?.summary?.inflow_flow_id || state.wizardProcs[0]?.Input_FlowID || 'F1_collected';
    state.wizardProcs.push({
      Input_FlowID: entry, Output_FlowID: _uniqueFlowName('F_new'),
      process: 'sorting', technology: 'mechanical',
      keyed_at: 'material', role: 'recovered', carrier_system: '',
    });
    renderProcessTable();
    renderFlowPreview();
  };

  $('#wiz-proc-table').addEventListener('input', (ev) => {
    const tr = ev.target.closest('tr');
    if (!tr || !ev.target.dataset.col) return;
    const idx = Number(tr.dataset.idx);
    state.wizardProcs[idx][ev.target.dataset.col] = ev.target.value;
    renderFlowPreview();
  });
  $('#wiz-proc-table').addEventListener('change', (ev) => {
    const tr = ev.target.closest('tr');
    if (!tr || !ev.target.dataset.col) return;
    const idx = Number(tr.dataset.idx);
    state.wizardProcs[idx][ev.target.dataset.col] = ev.target.value;
    renderFlowPreview();
  });
  $('#wiz-proc-table').addEventListener('click', (ev) => {
    const btn = ev.target.closest('.btn-del-proc');
    if (!btn) return;
    pushWizardProcUndo();
    state.wizardProcs.splice(Number(btn.dataset.idx), 1);
    renderProcessTable();
    renderFlowPreview();
    renderNodeInspector();
  });

  $('#btn-create-study').onclick = submitNewStudy;

  // Run Pipeline tab
  $('#run-study').onchange = () => {
    $('#run-years').dataset.touched = '';
    updateRunStudyMeta();
    setRunSettingsDirty(true);
  };
  $('#run-years').oninput = () => { $('#run-years').dataset.touched = '1'; setRunSettingsDirty(true); };
  $('#run-unit').onchange = () => setRunSettingsDirty(true);
  $('#run-draws').oninput = () => setRunSettingsDirty(true);
  $('#run-ram').oninput = () => setRunSettingsDirty(true);
  $('#run-sumrule').onchange = () => setRunSettingsDirty(true);
  if ($('#run-metal-wheel')) $('#run-metal-wheel').onchange = () => setRunSettingsDirty(true);
  $$('#tab-run .chip[data-draws]').forEach((c) => {
    c.onclick = () => { $('#run-draws').value = c.dataset.draws; setRunSettingsDirty(true); };
  });
  $('#btn-save-settings').onclick = saveRunSettings;
  $('#btn-open-params').onclick = () => openLocalPath('params.xlsx');
  $('#btn-reset-public').onclick = async () => {
    try {
      const r = await api('/api/settings/reset-public', { method: 'POST' });
      toast(r.message, 'ok');
    } catch (err) { toast(err.message, 'err'); }
  };
  $$('.btn-stage').forEach((b) => (b.onclick = () => startStage(b.dataset.stage)));
  $('#btn-run-all').onclick = () => startStage('all');
  $('#btn-cancel-job').onclick = async () => {
    if (!state.activeJobId) return;
    await api(`/api/jobs/${state.activeJobId}/cancel`, { method: 'POST' });
    toast('Stop requested…');
  };

  // TC Editor tab
  $('#tc-study').onchange = () => {
    if (!guardTCDirty('switch study')) {
      if (state.tcLastStudy) $('#tc-study').value = state.tcLastStudy;
      return;
    }
    syncSubCaseDropdown('#tc-study', '#tc-case-wrap', '#tc-case');
    loadTCs(true);
  };
  $('#tc-case').onchange = () => loadTCs(false);
  $('#tc-sheet').onchange = () => loadTCs(false);
  $('#tc-filter').onchange = renderTCEditor;
  $('#tc-search').oninput = renderTCEditor;
  $('#btn-tc-reload').onclick = () => loadTCs(false);
  $('#btn-tc-save').onclick = () => saveTCChanges(false);
  $('#btn-tc-draft-save').onclick = () => saveTCChanges(false);
  $('#btn-tc-draft-discard').onclick = () => {
    loadTCs(true);
    toast('Draft discarded — reloaded saved version from case.xlsx');
  };
  $('#btn-tc-autofill').onclick = () => autofillTCsFromDB(false);
  $('#btn-tc-open-excel').onclick = () => openLocalPath(`${activeTCCaseFolder()}/input_data/case.xlsx`);
  $('#btn-tc-history').onclick = () => openHistoryDrawer('case', activeTCCaseFolder());

  $('#tc-table').addEventListener('input', (ev) => {
    const tr = ev.target.closest('tr');
    if (!tr || !state.tcData) return;
    const idx = Number(tr.dataset.ridx);
    const col = ev.target.dataset.tcol;
    if (!col || col === 'is_residual') return;
    const row = state.tcData.rows[idx];
    row[col] = ev.target.value;
    row._blank = String(row.value || '').trim() === '';
    syncTCDirtyRow(idx);
  });

  $('#tc-table').addEventListener('click', (ev) => {
    const btn = ev.target.closest('.btn-tc-promote');
    if (!btn) return;
    promoteTCRowToDB(Number(btn.dataset.ridx));
  });

  $('#tc-table').addEventListener('change', (ev) => {
    const tr = ev.target.closest('tr');
    if (!tr || !state.tcData) return;
    const idx = Number(tr.dataset.ridx);
    const col = ev.target.dataset.tcol;
    if (!col) return;
    const row = state.tcData.rows[idx];
    const gKey = (r) => `${r.Input_FlowID}|${r.Input_layer}|${r.Input_layer_key}|${r.TC_target_layer}|${r.TC_target_key}`;

    if (col === 'is_residual') {
      const checked = ev.target.checked;
      row.is_residual = checked ? '1' : '';
      row._is_residual = checked;
      if (checked) {
        // Auto-calculate value = 1 - sum(other sibling outputs) for instant mass closure!
        const k = gKey(row);
        const othersSum = state.tcData.rows
          .filter((r, i) => i !== idx && gKey(r) === k)
          .reduce((acc, r) => acc + (parseFloat(r.value) || 0), 0);
        const rem = Math.max(0, Math.round((1.0 - othersSum) * 1e6) / 1e6);
        row.value = String(rem);
        row._blank = false;
        row.value_min = 'auto (1 - others)';
        row.value_max = 'auto (1 - others)';
      } else {
        row.value_min = row.value;
        row.value_max = row.value;
      }
      recomputeTCStats();
      syncTCDirtyRow(idx);
      renderTCEditor();
    } else {
      row[col] = ev.target.value;
      row._blank = String(row.value || '').trim() === '';
      syncTCDirtyRow(idx);
      if (col === 'value') {
        // If this group has exactly one residual row (and we edited a sibling), keep it balanced live!
        const k = gKey(row);
        const peerEntries = state.tcData.rows
          .map((r, i) => ({ r, i }))
          .filter(({ r }) => gKey(r) === k);
        const resPeers = peerEntries.filter(({ r, i }) => r._is_residual && i !== idx);
        if (!row._is_residual && resPeers.length === 1) {
          const { r: resRow, i: resIdx } = resPeers[0];
          const nonResSum = peerEntries
            .filter(({ i }) => i !== resIdx)
            .reduce((acc, { r }) => acc + (parseFloat(r.value) || 0), 0);
          resRow.value = String(Math.max(0, Math.round((1.0 - nonResSum) * 1e6) / 1e6));
          resRow._blank = false;
          syncTCDirtyRow(resIdx);
        }
        recomputeTCStats();
        renderTCEditor();
      }
    }
  });

  // Database tab
  $('#db-table').onchange = () => {
    state.dbOriginFilter = '';
    if ($('#db-table').value !== 'metal_wheel') state.dbExpertUnlock = false;
    loadDatabase();
  };
  $('#db-scope').onchange = () => { state.dbOriginFilter = ''; loadDatabase(); };
  $('#db-limit').onchange = loadDatabase;
  let dbTimer;
  $('#db-search').oninput = () => { clearTimeout(dbTimer); dbTimer = setTimeout(loadDatabase, 180); };
  $('#db-origin-pills').onclick = (ev) => {
    const chip = ev.target.closest('.chip');
    if (!chip) return;
    state.dbOriginFilter = chip.dataset.orig || '';
    loadDatabase();
  };
  $('#db-mw-unlock').onchange = () => {
    const wantsUnlock = $('#db-mw-unlock').checked;
    if (wantsUnlock && !confirm('Unlock UNEP Metal Wheel expert editing?\n\nThis table encodes thermodynamic partitioning rules. Automatic backups still protect every save.')) {
      $('#db-mw-unlock').checked = false;
      return;
    }
    state.dbExpertUnlock = wantsUnlock;
    loadDatabase();
  };
  $('#btn-db-add').onclick = () => openDBEditor('add', null);
  $('#db-viewer-table').addEventListener('click', (ev) => {
    const btn = ev.target.closest('.btn-db-edit');
    if (!btn) return;
    const row = state.dbRows[Number(btn.dataset.ridx)];
    if (row) openDBEditor('edit', row);
  });
  $('#btn-db-history').onclick = () => openHistoryDrawer('database', $('#db-scope').value);
  $('#btn-db-open-excel').onclick = () => {
    const p = $('#db-scope').value === 'local'
      ? 'data/raw/database_local/recovery_database.xlsx'
      : 'data/database/recovery_database.xlsx';
    openLocalPath(p);
  };

  // Database Add / Edit Drawer events
  $('#db-ed-close').onclick = closeDBEditor;
  $('#btn-db-ed-cancel').onclick = closeDBEditor;
  $('#db-editor-backdrop').onclick = (ev) => {
    if (ev.target.id === 'db-editor-backdrop') closeDBEditor();
  };
  $('#db-ed-proc-picker').onchange = () => {
    const pid = $('#db-ed-proc-picker').value;
    const hit = (state.dbSchema?.process_choices || []).find((p) => p.process_id === pid);
    if (!hit) return;
    const form = $('#db-ed-form');
    const setVal = (name, val) => {
      const el = form.querySelector(`[name="${name}"]`);
      if (el && !el.readOnly && !el.disabled) el.value = val;
    };
    setVal('process', hit.process);
    setVal('technology', hit.technology);
    setVal('process_id', hit.process_id);
  };
  $('#btn-db-ed-save').onclick = () => saveDBEditorRow(false);
  $('#btn-db-ed-delete').onclick = () => deleteDBEditorRow(false);

  // Version History Drawer events
  $('#hist-close').onclick = closeHistoryDrawer;
  $('#history-backdrop').onclick = (ev) => {
    if (ev.target.id === 'history-backdrop') closeHistoryDrawer();
  };
  $('#btn-hist-checkpoint').onclick = createManualCheckpoint;
  $('#hist-list').addEventListener('click', (ev) => {
    const prevBtn = ev.target.closest('.btn-snap-preview');
    if (prevBtn) {
      toggleSnapshotDiff(prevBtn.dataset.snapId, prevBtn);
      return;
    }
    const restBtn = ev.target.closest('.btn-snap-restore');
    if (restBtn) {
      restoreFromSnapshot(restBtn.dataset.snapId, restBtn.dataset.created || '');
    }
  });

  // Conflict Modal events
  $('#btn-conflict-cancel').onclick = closeConflictModal;
  $('#btn-conflict-x').onclick = closeConflictModal;
  $('#conflict-modal').onclick = (ev) => {
    if (ev.target.id === 'conflict-modal') closeConflictModal();
  };
  $('#btn-conflict-reload').onclick = () => {
    const fn = state.pendingConflict?.onReload;
    closeConflictModal();
    if (fn) fn();
  };
  $('#btn-conflict-overwrite').onclick = () => {
    const fn = state.pendingConflict?.onOverwrite;
    closeConflictModal();
    if (fn) fn();
  };

  window.addEventListener('beforeunload', (ev) => {
    if (state.tcDirtyRows.size > 0) {
      ev.preventDefault();
      ev.returnValue = '';
    }
  });

  // Results tab & Lightbox
  $('#res-study').onchange = () => {
    syncSubCaseDropdown('#res-study', '#res-case-wrap', '#res-case');
    loadResults();
  };
  $('#res-case').onchange = loadResults;
  $('#btn-res-refresh').onclick = loadResults;
  $('#btn-res-open-xlsx').onclick = () => state.resultsData && openLocalPath(state.resultsData.workbook_rel);
  $('#btn-res-open-figs').onclick = () => state.resultsData && openLocalPath(state.resultsData.figures_dir_rel);

  $('#fig-group-tabs').onclick = (ev) => {
    const b = ev.target.closest('.subtab');
    if (!b) return;
    state.figGroup = b.dataset.fgroup;
    $$('#fig-group-tabs .subtab').forEach((x) => x.classList.toggle('active', x === b));
    renderFigureGallery();
  };
  $('#res-sheet-tabs').onclick = (ev) => {
    const b = ev.target.closest('.subtab');
    if (!b) return;
    state.resSheet = b.dataset.rsheet;
    $$('#res-sheet-tabs .subtab').forEach((x) => x.classList.toggle('active', x === b));
    renderResultTable();
  };
  $('#fig-gallery').onclick = (ev) => {
    const card = ev.target.closest('.fig-card');
    if (!card) return;
    $('#lightbox-title').textContent = card.dataset.title;
    $('#lightbox-img').src = card.dataset.url;
    $('#lightbox').classList.remove('hidden');
  };
  $('#lightbox-close').onclick = () => $('#lightbox').classList.add('hidden');
  $('#lightbox').onclick = (ev) => { if (ev.target.id === 'lightbox') $('#lightbox').classList.add('hidden'); };
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape') return;
    closeConflictModal();
    closeDBEditor();
    closeHistoryDrawer();
    $('#lightbox').classList.add('hidden');
    if (state.flowFullscreen) {
      state.flowFullscreen = false;
      $('#flow-preview-wrap').classList.remove('fullscreen');
      $('#btn-flow-fullscreen').textContent = '⛶ Full Screen';
      setTimeout(fitFlowToViewport, 30);
    }
  });
}

async function boot() {
  bindEvents();
  try {
    await loadState();
    await initWizardTemplates();
  } catch (err) {
    toast(`Startup error: ${err.message}`, 'err');
  }
}

boot();
