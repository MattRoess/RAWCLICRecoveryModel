/* RAWCLIC Recovery Model — Zero-Dependency Frontend Controller */
'use strict';

const state = {
  app: null,
  wizardStep: 1,
  wizardTier: 'local',
  wizardTemplates: [],
  sampleInputs: '',
  sampleComp: '',
  wizardProcs: [],
  wizardInspect: null,
  flowZoom: 1.0,
  flowBaseW: 920,
  flowBaseH: 260,
  flowFullscreen: false,
  tcData: null,
  dbOriginFilter: '',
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
    throw new Error(data.error || `Request failed (${res.status})`);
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

function populateStudyDropdowns() {
  const studies = state.app?.studies || [];
  const activeId = state.app?.settings?.['run.study'] || '';

  const buildOptions = (selectedId) =>
    studies
      .map((s) => {
        const tag = s.scope === 'private' ? '[Private]' : '[Public]';
        const sel = s.study_id === selectedId ? 'selected' : '';
        return `<option value="${esc(s.study_id)}" ${sel}>${esc(s.study_id)} ${tag} — ${esc(s.combine_title || s.primary_folder)}</option>`;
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

  populateStudyDropdowns();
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

async function initWizardTemplates() {
  const data = await api('/api/wizard/templates');
  state.wizardTemplates = data.templates || [];
  state.sampleInputs = data.sample_inputs_csv || '';
  state.sampleComp = data.sample_composition_csv || '';

  $('#wiz-template-select').innerHTML = state.wizardTemplates
    .map((t) => `<option value="${esc(t.id)}">${esc(t.name)}</option>`)
    .join('');
  applySelectedTemplate();
}

function applySelectedTemplate() {
  const id = $('#wiz-template-select').value;
  const tpl = state.wizardTemplates.find((t) => t.id === id) || state.wizardTemplates[0];
  if (!tpl) return;
  $('#wiz-template-desc').textContent = tpl.description || '';
  state.wizardProcs = (tpl.processes || []).map((r) => ({ ...r }));
  renderProcessTable();
  renderFlowPreview();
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
  if (statsEl) statsEl.textContent = `(${nodes.length} flows, ${edges.length} arrows · drag to pan, Ctrl+scroll to zoom)`;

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
    const tip = m
      ? `${n} · role: ${m.role || 'intermediate'}${m.process ? ' · ' + m.process : ''}${m.carrier_system ? ' · Metal Wheel: ' + m.carrier_system : ''}`
      : `${n} (entry inflow)`;
    out += `<g><title>${esc(tip)}</title><rect x="${p.x}" y="${p.y}" width="${boxW}" height="${boxH}" rx="6" fill="${c.fill}" stroke="${c.stroke}" stroke-width="1.5"/>` +
      `<text x="${p.x + boxW / 2}" y="${p.y + 21}" text-anchor="middle" fill="${c.ink}" font-size="12" font-weight="700" font-family="Luciole, sans-serif">${esc(label)}</text></g>`;
  }
  svg.innerHTML = out;
  if (autoFit) {
    fitFlowToViewport();
  } else {
    applyFlowZoom(state.flowZoom);
  }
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
    `;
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
      }),
    });
    box.classList.add(data.ok ? 'ok' : 'err');
    if (!data.ok) {
      box.innerHTML = `<strong>Folder check failed:</strong> ${esc((data.errors || []).join('; '))}`;
    } else {
      box.innerHTML = `<strong>Upstream Folder Ready!</strong> Found <code>${data.npy_count}</code> .npy arrays at <code>${esc(data.resolved_path)}</code>.<br><span class="small muted">Flows: ${esc((data.flows || []).join(', '))} | Years: ${esc((data.years || []).join(', '))}</span>`;
    }
  } catch (err) {
    box.classList.add('err');
    box.textContent = err.message;
  }
}

function renderWizardSummary() {
  const isPrivate = $('input[name="wiz-scope"]:checked')?.value === 'private';
  const sid = $('#wiz-study-id').value.trim() || '(not set yet)';
  const folder = isPrivate ? `data/raw/${sid}` : `data/${sid}`;
  const procs = state.wizardProcs.filter((r) => r.Input_FlowID && r.Output_FlowID);
  const mwLinks = procs.filter((r) => r.carrier_system).length;
  $('#wiz-review-summary').innerHTML = `
    <div class="kpi"><div class="kpi-label">Study ID</div><div class="kpi-val">${esc(sid)}</div></div>
    <div class="kpi"><div class="kpi-label">Folder &amp; Privacy</div><div class="kpi-val" style="font-size:14px;">${esc(folder)} (${isPrivate ? 'Private' : 'Public'})</div></div>
    <div class="kpi"><div class="kpi-label">Input Tier</div><div class="kpi-val">${state.wizardTier === 'local' ? 'Tier A (CSVs)' : 'Tier B (.npy)'}</div></div>
    <div class="kpi"><div class="kpi-label">Process Arrows / MW Links</div><div class="kpi-val">${procs.length} / ${mwLinks}</div></div>
  `;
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
    $('#wiz-go-tcs').onclick = () => { state.tcData = null; switchTab('tcs'); };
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
      }),
    });
    populateStudyDropdowns();
    toast('Saved active settings into params.xlsx', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function startStage(stage) {
  const study = $('#run-study').value;
  const draws = Number($('#run-draws').value) || 10000;
  $('#job-log').textContent = '';
  $('#job-highlights').classList.add('hidden');
  state.jobLineCursor = 0;

  try {
    const job = await api('/api/run', {
      method: 'POST',
      body: JSON.stringify({
        stage,
        study,
        draws: stage === '04' || stage === 'all' ? draws : null,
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
  if (chips.length) {
    hl.innerHTML = chips.join(' ');
    hl.classList.remove('hidden');
  }
}

/* ======================================================================
   TAB 3: TRANSFER COEFFICIENT EDITOR
   ====================================================================== */

function activeTCCaseFolder() {
  const sid = $('#tc-study').value;
  const st = (state.app?.studies || []).find((s) => s.study_id === sid);
  return st ? st.primary_folder : '';
}

async function loadTCs() {
  const folder = activeTCCaseFolder();
  const sheet = $('#tc-sheet').value;
  if (!folder) return;
  try {
    state.tcData = await api(`/api/tcs?case=${encodeURIComponent(folder)}&sheet=${encodeURIComponent(sheet)}`);
    renderTCEditor();
  } catch (err) {
    toast(err.message, 'err');
  }
}

function renderTCEditor() {
  const d = state.tcData;
  const tbody = $('#tc-table tbody');
  if (!d || !d.exists) {
    $('#tc-stats').innerHTML = '';
    tbody.innerHTML = `<tr><td colspan="11" class="muted">Sheet <code>${esc(d?.sheet || 'TCs')}</code> does not exist in this study.</td></tr>`;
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
  const origins = state.app?.vocabularies?.source_origins || [];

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
      const cls = r._is_residual ? 'row-residual' : r._blank ? 'row-blank' : '';
      const sumBadge = r._group_ok
        ? `<span class="badge badge-ok">${r._group_sum?.toFixed(3)}</span>`
        : `<span class="badge badge-err">${r._group_sum !== null ? r._group_sum.toFixed(3) : '?'}</span>`;
      const provCls = `prov-${r.source_origin || 'pure_estimate'}`;
      return `
        <tr class="${cls}" data-ridx="${idx}">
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
        </tr>`;
    })
    .join('');
}

async function saveTCChanges() {
  if (!state.tcData || !state.tcData.exists) return;
  try {
    state.tcData = await api('/api/tcs/save', {
      method: 'POST',
      body: JSON.stringify({
        case: state.tcData.case,
        sheet: state.tcData.sheet,
        columns: state.tcData.columns,
        rows: state.tcData.rows,
      }),
    });
    renderTCEditor();
    toast('Saved TCs to case.xlsx (grey auto-residual styling applied)', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

async function autofillTCsFromDB() {
  const folder = activeTCCaseFolder();
  if (!folder) return;
  try {
    state.tcData = await api('/api/tcs/autofill', {
      method: 'POST',
      body: JSON.stringify({ case: folder, metal_wheel_zeros: true }),
    });
    renderTCEditor();
    const s = state.tcData.autofill_summary?.TCs;
    toast(s ? `Filled ${s.filled} row(s) from DB (${s.missing} remaining blank)` : 'Auto-fill completed', 'ok');
  } catch (err) {
    toast(err.message, 'err');
  }
}

/* ======================================================================
   TAB 4: COMMON DATABASE & METAL WHEEL
   ====================================================================== */

async function loadDatabase() {
  const table = $('#db-table').value;
  const scope = $('#db-scope').value;
  const q = $('#db-search').value.trim();
  const origin = table === 'transfer_coefficients' ? state.dbOriginFilter : '';

  try {
    const data = await api(
      `/api/database?table=${encodeURIComponent(table)}&scope=${encodeURIComponent(scope)}&q=${encodeURIComponent(q)}&origin=${encodeURIComponent(origin)}&limit=250`
    );

    $('#trans-add-bar').classList.toggle('hidden', table !== 'translations');
    $('#db-count-label').textContent = `Showing ${data.rows.length} of ${data.filtered} matching rows (${data.total} total in ${table}).`;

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
      const preferred = ['process', 'technology', 'target_key', 'output_stream', 'tc_type', 'value', 'value_min', 'value_max', 'source_origin', 'source', 'estimation_method'];
      cols = preferred.filter((c) => cols.includes(c));
    }
    const tbl = $('#db-viewer-table');
    tbl.querySelector('thead').innerHTML = `<tr>${cols.map((c) => `<th>${esc(c)}</th>`).join('')}</tr>`;
    tbl.querySelector('tbody').innerHTML = data.rows
      .map((row) => {
        const orig = row.source_origin;
        const rowStyle = orig && state.app?.vocabularies?.source_origin_styles?.[orig]
          ? `style="background:${state.app.vocabularies.source_origin_styles[orig].color};"`
          : '';
        return `<tr ${rowStyle}>${cols.map((c) => `<td class="db-cell" title="${esc(row[c])}">${esc(row[c])}</td>`).join('')}</tr>`;
      })
      .join('');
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
  try {
    state.resultsData = await api(`/api/results?study=${encodeURIComponent(sid)}`);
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
  // Top tabs
  $$('.tab-btn').forEach((b) => (b.onclick = () => switchTab(b.dataset.tab)));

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

  // Drag-to-pan and Ctrl/Cmd+Wheel zoom on the flowsheet viewport
  const vp = $('#wiz-flow-viewport');
  let dragStart = null;
  vp.addEventListener('mousedown', (ev) => {
    if (ev.button !== 0) return;
    dragStart = { x: ev.clientX, y: ev.clientY, left: vp.scrollLeft, top: vp.scrollTop };
    vp.classList.add('dragging');
  });
  window.addEventListener('mousemove', (ev) => {
    if (!dragStart) return;
    vp.scrollLeft = dragStart.left - (ev.clientX - dragStart.x);
    vp.scrollTop = dragStart.top - (ev.clientY - dragStart.y);
  });
  window.addEventListener('mouseup', () => {
    if (!dragStart) return;
    dragStart = null;
    vp.classList.remove('dragging');
  });
  vp.addEventListener('wheel', (ev) => {
    if (!ev.ctrlKey && !ev.metaKey) return;
    ev.preventDefault();
    const step = ev.deltaY < 0 ? 0.15 : -0.15;
    applyFlowZoom(state.flowZoom + step);
  }, { passive: false });
  $('#btn-add-proc-row').onclick = () => {
    state.wizardProcs.push({
      Input_FlowID: 'F1_collected', Output_FlowID: 'F_new',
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
    state.wizardProcs.splice(Number(btn.dataset.idx), 1);
    renderProcessTable();
    renderFlowPreview();
  });

  $('#btn-create-study').onclick = submitNewStudy;

  // Run Pipeline tab
  $('#run-study').onchange = () => {
    $('#run-years').dataset.touched = '';
    updateRunStudyMeta();
  };
  $('#run-years').oninput = () => { $('#run-years').dataset.touched = '1'; };
  $$('#tab-run .chip[data-draws]').forEach((c) => {
    c.onclick = () => { $('#run-draws').value = c.dataset.draws; };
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
  $('#tc-study').onchange = loadTCs;
  $('#tc-sheet').onchange = loadTCs;
  $('#tc-filter').onchange = renderTCEditor;
  $('#tc-search').oninput = renderTCEditor;
  $('#btn-tc-reload').onclick = loadTCs;
  $('#btn-tc-save').onclick = saveTCChanges;
  $('#btn-tc-autofill').onclick = autofillTCsFromDB;
  $('#btn-tc-open-excel').onclick = () => openLocalPath(`${activeTCCaseFolder()}/input_data/case.xlsx`);

  $('#tc-table').addEventListener('change', (ev) => {
    const tr = ev.target.closest('tr');
    if (!tr || !state.tcData) return;
    const idx = Number(tr.dataset.ridx);
    const col = ev.target.dataset.tcol;
    if (!col) return;
    const row = state.tcData.rows[idx];
    if (col === 'is_residual') {
      const checked = ev.target.checked;
      row.is_residual = checked ? '1' : '';
      row._is_residual = checked;
      if (checked) {
        row.value_min = 'auto (1 - others)';
        row.value_max = 'auto (1 - others)';
      } else {
        row.value_min = row.value;
        row.value_max = row.value;
      }
      renderTCEditor();
    } else {
      row[col] = ev.target.value;
      row._blank = String(row.value || '').trim() === '';
      if (col === 'value') {
        // Recompute live group sum for immediate green/red feedback
        const gKey = (r) => `${r.Input_FlowID}|${r.Input_layer}|${r.Input_layer_key}|${r.TC_target_layer}|${r.TC_target_key}`;
        const k = gKey(row);
        const peers = state.tcData.rows.filter((r) => gKey(r) === k);
        const total = peers.reduce((acc, r) => acc + (parseFloat(r.value) || 0), 0);
        const ok = Math.abs(total - 1.0) <= 1e-4;
        peers.forEach((r) => {
          r._group_sum = Math.round(total * 1e6) / 1e6;
          r._group_ok = ok;
        });
        renderTCEditor();
      }
    }
  });

  // Database tab
  $('#db-table').onchange = () => { state.dbOriginFilter = ''; loadDatabase(); };
  $('#db-scope').onchange = () => { state.dbOriginFilter = ''; loadDatabase(); };
  let dbTimer;
  $('#db-search').oninput = () => { clearTimeout(dbTimer); dbTimer = setTimeout(loadDatabase, 180); };
  $('#db-origin-pills').onclick = (ev) => {
    const chip = ev.target.closest('.chip');
    if (!chip) return;
    state.dbOriginFilter = chip.dataset.orig || '';
    loadDatabase();
  };
  $('#btn-db-open-excel').onclick = () => {
    const p = $('#db-scope').value === 'local'
      ? 'data/raw/database_local/recovery_database.xlsx'
      : 'data/database/recovery_database.xlsx';
    openLocalPath(p);
  };
  $('#btn-save-trans').onclick = async () => {
    try {
      await api('/api/database/translation', {
        method: 'POST',
        body: JSON.stringify({
          scope_db: $('#db-scope').value,
          scope: $('#trans-scope-in').value,
          raw_name: $('#trans-raw-in').value.trim(),
          display_name: $('#trans-disp-in').value.trim(),
        }),
      });
      $('#trans-raw-in').value = '';
      $('#trans-disp-in').value = '';
      toast('Saved manual display label & synced database', 'ok');
      loadDatabase();
    } catch (err) { toast(err.message, 'err'); }
  };

  // Results tab & Lightbox
  $('#res-study').onchange = loadResults;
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
