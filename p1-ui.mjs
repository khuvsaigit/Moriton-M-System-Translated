export function localApiBase(value) {
  const url = new URL(value);
  if (url.protocol !== 'http:' || !['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
      || url.username || url.password || url.pathname !== '/' || url.search || url.hash) {
    throw new Error('Use an HTTP localhost API origin, such as http://localhost:8001.');
  }
  return url.origin;
}

const sections = [
  ['branch', 'Current branch', ['branch.read'], '🏢'],
  ['inpatient-priority-area', 'Inpatient priority review', ['inpatient.read', 'inpatient.manage', 'inpatient.assessment.create', 'inpatient.priority.review'], '🏥'],
  ['leads', 'Lead management', ['lead.read', 'lead.create', 'lead.update', 'lead.assign', 'lead.activity.create', 'reception.read', 'reception.create', 'intake.operator.create', 'call24.intake.create'], '📞'],
  ['appointments', 'Appointments and roster', ['appointment.read', 'appointment.request', 'roster.read', 'roster.manage'], '🗓️'],
  ['audit', 'Audit history', ['audit.read'], '📋'],
];
export function visibleSections(permissions) {
  return sections.filter(([, , actions]) => actions.some((action) => permissions.includes(action)));
}

export function createClient(base, fetcher = globalThis.fetch) {
  const origin = localApiBase(base);
  let csrf = '';
  return {
    setCsrf(value) { csrf = value; },
    async request(path, { method = 'GET', body } = {}) {
      if (!path.startsWith('/api/v1/') || path.includes('://')) throw new Error('Invalid API path.');
      const headers = { Accept: 'application/json' };
      if (body !== undefined) headers['Content-Type'] = 'application/json';
      if (csrf) headers['X-CSRFToken'] = csrf;
      const response = await fetcher(origin + path, { method, headers,
        body: body === undefined ? undefined : JSON.stringify(body), credentials: 'include', redirect: 'error' });
      let data = null;
      if (response.status !== 204) {
        const payload = await response.text();
        if (payload) {
          try { data = JSON.parse(payload); } catch {
            const message = response.status === 401
              ? 'The P1 session has expired. Reconnect the P1 Clinical API session and try again.'
              : `The Clinical API returned a non-JSON response (HTTP ${response.status}). Check the API service and reconnect the P1 session if needed.`;
            const error = new Error(message);
            error.status = response.status;
            throw error;
          }
        }
      }
      if (!response.ok) {
        const error = new Error(data?.error?.message || data?.detail || JSON.stringify(data));
        error.status = response.status;
        error.payload = data;
        throw error;
      }
      return data;
    },
  };
}

/** Create the shared-UAT API client. The API is same-origin behind the approved
 * CloudFront/API routing, and the bearer token is kept in the auth module's
 * memory. This deliberately does not use cookies or the local dev-session API.
 */
export function createUatClient(getAccessToken, fetcher = globalThis.fetch) {
  if (typeof getAccessToken !== 'function') throw new TypeError('A UAT access-token provider is required.');
  return {
    async request(path, { method = 'GET', body } = {}) {
      if (!path.startsWith('/api/v1/') || path.includes('://')) throw new Error('Invalid API path.');
      const token = await getAccessToken();
      if (!token) throw new Error('Sign in to the Moriton UAT environment and try again.');
      const headers = { Accept: 'application/json', Authorization: `Bearer ${token}` };
      if (body !== undefined) headers['Content-Type'] = 'application/json';
      const response = await fetcher(path, { method, headers,
        body: body === undefined ? undefined : JSON.stringify(body), credentials: 'omit',
        cache: 'no-store', redirect: 'error' });
      let data = null;
      if (response.status !== 204) {
        const payload = await response.text();
        if (payload) { try { data = JSON.parse(payload); } catch { throw new Error(`Clinical API returned non-JSON (HTTP ${response.status}).`); } }
      }
      if (!response.ok) {
        const error = new Error(data?.error?.message || data?.detail || `Clinical API request failed (HTTP ${response.status}).`);
        error.status = response.status; error.payload = data; throw error;
      }
      return data;
    },
  };
}

if (typeof document !== 'undefined') initialize();

function initialize() {
  const $ = (id) => document.getElementById(id);
  const placements = { branch: 'page-dashboard', 'inpatient-priority-area': 'page-inpatient', leads: 'page-leads', appointments: 'page-planned', audit: 'page-history' };
  for (const [id, target] of Object.entries(placements)) {
    const area = $(id);
    area.classList.remove('page', 'wb-page');
    area.classList.add('p1-inline-area');
    area.hidden = true;
    $(target).prepend(area);
  }
  $('p1-connect-card').append($('p1-status'));
  $('p1-mobile-nav').hidden = true;
  for (const id of ['p1-nav-heading', 'p1-nav-list', 'p1-drawer-heading', 'p1-drawer-list']) $(id).hidden = true;
  let client, session, profile = null, cursor = null, branchTimezone = 'Asia/Ulaanbaatar', screeningForms = [], screeningVisits = [];
  let clinicalVisits = [], currentClinicalNote = null;
  let inpatientEpisodes = [];
  let feedbackTimer = null;
  let feedbackTargetTimer = null;
  let feedbackRevision = 0;
  const can = (permission) => session?.permissions.includes(permission);
  const element = (tag, text) => { const node = document.createElement(tag); if (text !== undefined) node.textContent = String(text); return node; };
  const feedback = element('div'); feedback.id = 'p1-feedback'; feedback.hidden = true;
  feedback.setAttribute('role', 'status'); feedback.setAttribute('aria-live', 'polite'); document.body.append(feedback);
  function message(text, error = false) {
    feedbackRevision += 1;
    $('p1-status').textContent = text; $('p1-status').className = error ? 'error' : 'ok';
    feedback.textContent = text; feedback.hidden = !text; feedback.className = error ? 'error' : 'ok';
    feedback.setAttribute('role', error ? 'alert' : 'status');
    clearTimeout(feedbackTimer);
    if (text) feedbackTimer = setTimeout(() => { feedback.hidden = true; }, error ? 5000 : 9000);
  }
  window.addEventListener('unhandledrejection', (event) => {
    const reason = event.reason;
    message(reason instanceof Error ? reason.message : String(reason || 'An action failed unexpectedly.'), true);
  });
  window.addEventListener('error', (event) => {
    if (event.message) message(`The page could not complete an action: ${event.message}`, true);
  });
  function clearSession() {
    session = null; profile = null; cursor = null;
    window.p1ClinicalApi = null;
    $('p1-nav-list').replaceChildren(); $('p1-mobile-nav').replaceChildren();
    $('p1-drawer-list').replaceChildren();
    for (const id of ['p1-nav-heading', 'p1-nav-list', 'p1-drawer-heading', 'p1-drawer-list']) $(id).hidden = true;
    document.body.classList.remove('p1-active');
    $('p1-identity').textContent = 'No active local session.';
    $('p1-api-state').textContent = 'Not connected';
    $('p1-logout').disabled = true;
    $('p1-connect').disabled = false;
    restoreLegacyMenus();
    for (const [id] of sections) $(id).hidden = true;
    $('leads').hidden = true; $('call-intake-form').reset();
    $('inpatient-priority-area').hidden = true;
    $('inpatient-priority-records').replaceChildren(); $('inpatient-assessment-history').replaceChildren();
    $('inpatient-episode-form').reset(); $('inpatient-assessment-form').reset(); $('inpatient-assessment-form').hidden = true;
    inpatientEpisodes = [];
    $('workbench-home').hidden = true; $('workbench-home').classList.remove('active');
    $('p1-connect-card').hidden = false;
    for (const id of ['appointment-records', 'roster-records', 'audit-records']) $(id).replaceChildren();
    for (const id of ['lead-records', 'lead-timeline']) $(id).replaceChildren();
    $('reception-match-review').replaceChildren();
    $('reception-intake-records').replaceChildren();
    for (const id of ['lead-form', 'lead-activity-form', 'lead-intake-link-form']) $(id).reset();
    leadRows = []; intakeRows = []; receptionRows = []; horseRows = []; leadEditableChoices = [];
    $('api-visit-records').replaceChildren(); $('api-reception-records').replaceChildren(); $('api-waiting-area').hidden = true;
    $('screening-area').hidden = true; $('screening-questions').replaceChildren(); $('screening-review-note').textContent = '';
    $('screening-review-records').replaceChildren();
    $('p1-pharmacy-area').hidden = true; $('legacy-pharmacy-view').hidden = false;
    $('p1-pharmacy-status').textContent = ''; $('p1-prescription-records').replaceChildren();
    $('p1-prescription-form').reset(); $('p1-prescription-form').hidden = true;
    $('clinical-draft-area').hidden = true; $('clinical-draft-form').reset(); $('clinical-draft-status').textContent = '';
    $('clinical-draft-version').value = 'No draft note'; clinicalVisits = []; currentClinicalNote = null;
    screeningForms = []; screeningVisits = [];
    $('legacy-waiting-view').hidden = false;
    for (const select of document.querySelectorAll('#appointment-resource')) select.replaceChildren();
    for (const id of ['branch-form']) $(id).reset();
    $('branch-record').textContent = '';
    window.p1OriginalRegistrationReady?.();
  }
  window.p1Exit = () => {
    document.body.classList.remove('p1-active');
  };
  window.p1Disconnect = async () => {
    try { if (client && session) await client.request('/api/v1/session', { method: 'DELETE' }); }
    finally { clearSession(); }
  };
  async function run(task) {
    try { return await task(); } catch (error) {
      if (error.status === 401) clearSession();
      const errorText = error instanceof Error ? error.message : String(error || 'The action could not be completed. Please try again.');
      const active = document.querySelector('.page.active')?.id;
      const target = active === 'page-dashboard' ? $('branch-status')
        : active === 'page-waiting' ? $('api-waiting-status')
        : active === 'page-planned' ? $('schedule-status')
        : active === 'page-history' ? $('audit-status')
        : active === 'page-inpatient' ? $('inpatient-priority-status')
          : active === 'page-exam' && !$('screening-area').hidden ? $('screening-status')
            : active === 'page-pharmacy' && !$('p1-pharmacy-area').hidden ? $('p1-pharmacy-status') : $('p1-status');
      target.textContent = errorText; target.className = 'p1-api-status error';
      message(errorText, true);
      clearTimeout(feedbackTargetTimer);
      feedbackTargetTimer = setTimeout(() => {
        if (target.textContent === errorText) { target.textContent = ''; target.className = 'p1-api-status'; }
      }, 5000);
    }
  }
  const values = (form) => Object.fromEntries(new FormData(form).entries());
  function normalizeMongolianPhone(value) {
    const compact = String(value || '').replace(/[\s().-]/g, '');
    if (/^\d{8}$/.test(compact)) return `+976${compact}`;
    return /^\+976\d{8}$/.test(compact) ? compact : '';
  }
  function mongolianNationalDigits(value) {
    return normalizeMongolianPhone(value).replace(/^\+976/, '');
  }
  function bindMongolianPhone(input) {
    const validate = () => input.setCustomValidity(
      input.value.trim() && !normalizeMongolianPhone(input.value)
        ? 'Enter exactly 8 Mongolian phone digits after the +976 country code.' : '',
    );
    input.addEventListener('input', () => {
      if (/^\+976/.test(input.value.trim())) input.value = input.value.trim().replace(/^\+976[\s().-]*/, '');
      validate();
    });
    input.addEventListener('change', validate);
  }
  bindMongolianPhone($('call-intake-form').elements.phone);
  bindMongolianPhone($('lead-form').elements.phone);
  function iso(value) {
    if (!value) throw new Error('Enter a valid date and time.');
    if (/(?:Z|[+-]\d\d:\d\d)$/.test(value)) {
      const explicit = new Date(value);
      if (!Number.isFinite(explicit.getTime())) throw new Error('Enter a valid date and time.');
      return explicit.toISOString();
    }
    const match = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d)$/.exec(value);
    if (!match) throw new Error('Enter a valid date and time.');
    const desired = match.slice(1).map(Number);
    const targetUtc = Date.UTC(desired[0], desired[1] - 1, desired[2], desired[3], desired[4]);
    let guess = targetUtc;
    for (let i = 0; i < 4; i += 1) {
      const parts = new Intl.DateTimeFormat('en-CA', { timeZone: branchTimezone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(guess));
      const wall = Object.fromEntries(parts.map((part) => [part.type, Number(part.value)]));
      const represented = Date.UTC(wall.year, wall.month - 1, wall.day, wall.hour, wall.minute);
      guess += targetUtc - represented;
    }
    const check = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: branchTimezone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(guess)).map((part) => [part.type, Number(part.value)]));
    if (check.year !== desired[0] || check.month !== desired[1] || check.day !== desired[2] || check.hour !== desired[3] || check.minute !== desired[4])
      throw new Error('This local time is not valid in the branch timezone.');
    const date = new Date(guess);
    if (!Number.isFinite(date.getTime())) throw new Error('Enter a valid date and time.');
    return date.toISOString();
  }
  function table(target, headers, rows) {
    const grid = element('table'), head = element('tr'); headers.forEach((label) => head.append(element('th', label)));
    const thead = element('thead'); thead.append(head); grid.append(thead);
    const body = element('tbody');
    for (const row of rows) { const tr = element('tr'); for (const value of row) { const td = element('td'); td.append(value instanceof Node ? value : element('span', value ?? '—')); tr.append(td); } body.append(tr); }
    grid.append(body); $(target).replaceChildren(grid); $(target).classList.add('scroll');
    if (!rows.length) $(target).append(element('p', 'No records in this branch/window.'));
  }
  function button(label, action) {
    const b = element('button', label); b.type = 'button'; b.className = 'btn btn-xs';
    b.addEventListener('click', () => run(async () => {
      b.disabled = true; const priorFeedback = feedbackRevision;
      try { const result = await action(); if (result !== false && feedbackRevision === priorFeedback) message('Action completed successfully.'); }
      finally { b.disabled = false; }
    }));
    return b;
  }
  function actionDialog(title, fields, submitLabel = 'Save') {
    return new Promise((resolve) => {
      const dialog = element('dialog'); dialog.className = 'p1-action-dialog';
      const formNode = element('form'); formNode.className = 'p1-action-dialog-form';
      formNode.noValidate = false;
      formNode.append(element('h2', title));
      const controls = new Map();
      for (const field of fields) {
        const wrapper = element('div'); wrapper.className = 'fld';
        wrapper.append(element('label', field.label));
        let control;
        if (field.type === 'select') {
          control = element('select'); control.className = 'inp';
          for (const option of field.options || []) control.add(new Option(option.label, option.value));
        } else if (field.type === 'textarea') {
          control = element('textarea'); control.className = 'inp'; control.rows = field.rows || 3;
        } else {
          control = element('input'); control.className = 'inp'; control.type = field.type || 'text';
        }
        control.name = field.name; control.value = field.value ?? '';
        control.required = Boolean(field.required);
        if (field.maxLength) control.maxLength = field.maxLength;
        if (field.placeholder) control.placeholder = field.placeholder;
        if (field.help) wrapper.append(control, element('small', field.help)); else wrapper.append(control);
        controls.set(field.name, control); formNode.append(wrapper);
      }
      const actions = element('div'); actions.className = 'p1-action-dialog-actions';
      const cancel = element('button', 'Cancel'); cancel.type = 'button'; cancel.className = 'btn';
      const submit = element('button', submitLabel); submit.type = 'submit'; submit.className = 'btn btn-p';
      actions.append(cancel, submit); formNode.append(actions); dialog.append(formNode);
      let settled = false;
      const finish = (value) => { if (settled) return; settled = true; resolve(value); dialog.close(); dialog.remove(); };
      cancel.addEventListener('click', () => finish(null));
      dialog.addEventListener('cancel', (event) => { event.preventDefault(); finish(null); });
      formNode.addEventListener('submit', (event) => {
        event.preventDefault();
        if (!formNode.reportValidity()) return;
        finish(Object.fromEntries([...controls].map(([name, control]) => [name, control.value.trim()])));
      });
      document.body.append(dialog); dialog.showModal(); controls.values().next().value?.focus();
    });
  }
  async function confirmDialog(title, promptText, submitLabel = 'Confirm') {
    const result = await actionDialog(title, [{ name: 'confirm', label: promptText, type: 'select', required: true,
      options: [{ value: '', label: 'Choose…' }, { value: 'yes', label: 'Yes, continue' }] }], submitLabel);
    return result?.confirm === 'yes';
  }
  function options(select, rows, label, value = (row) => row.id) {
    const prior = select.multiple ? [...select.selectedOptions].map((item) => item.value) : [select.value];
    select.replaceChildren(new Option('Select a record', ''));
    rows.forEach((row) => select.add(new Option(label(row), value(row))));
    if (select.multiple) [...select.options].forEach((option) => { option.selected = prior.includes(option.value); });
    else if (prior[0] && rows.some((row) => value(row) === prior[0])) select.value = prior[0];
  }
  function configureMenus() {
    for (const id of ['p1-nav-heading', 'p1-nav-list', 'p1-drawer-heading', 'p1-drawer-list', 'p1-mobile-nav']) $(id).hidden = true;
    $('branch').hidden = !can('branch.read') && !can('branch.manage');
  const canLeads = can('lead.read') || can('lead.create') || can('lead.update') || can('lead.assign') || can('lead.activity.create') || can('reception.read') || can('reception.create') || can('intake.operator.create') || can('call24.intake.create');
    $('leads').hidden = !canLeads;
    $('appointments').hidden = !can('appointment.read') && !can('appointment.request') && !can('roster.read') && !can('roster.manage');
    const canInpatientPriority = ['inpatient.read', 'inpatient.manage', 'inpatient.assessment.create', 'inpatient.priority.review', 'inpatient.priority_list.generate', 'inpatient.priority_list.approve', 'inpatient.priority_list.publish', 'inpatient.assignment.manage']
      .some((permission) => can(permission));
    $('inpatient-priority-area').hidden = !canInpatientPriority;
    $('inpatient-episode-form').hidden = !can('inpatient.manage') || !can('registry.read');
    $('inpatient-assessment-form').hidden = !can('inpatient.assessment.create');
    $('lead-management-area').hidden = !canLeads;
    $('call-intake-card').hidden = !(can('intake.operator.create') || can('call24.intake.create'));
    $('lead-create-choice-field').hidden = !can('lead.create');
    $('reception-intake-record-area').hidden = !can('reception.read');
    $('audit').hidden = !can('audit.read');
    const pharmacyAllowed = can('pharmacy.read') || can('pharmacy.prescribe');
    $('p1-pharmacy-area').hidden = !pharmacyAllowed;
    $('legacy-pharmacy-view').hidden = true;
    $('p1-prescription-form').hidden = !can('pharmacy.prescribe') || !can('visit.read');
    $('screening-area').hidden = !can('screening.read') && !can('screening.review.read');
    $('screening-form').hidden = !can('screening.read');
    $('screening-review-area').hidden = !can('screening.review.read');
    $('screening-submit').hidden = !can('screening.submit');
    $('clinical-draft-area').hidden = !can('visit.read') || !can('clinical_note.draft.write');
    $('workbench-home').hidden = true;
    const pageRules = {
      register: ['registry.create', 'registry.read'],
      waiting: ['visit.read'],
      planned: ['appointment.read', 'appointment.request', 'roster.read', 'roster.manage'],
      inpatient: ['inpatient.read', 'inpatient.manage', 'inpatient.assessment.create', 'inpatient.priority.review', 'inpatient.priority_list.generate', 'inpatient.priority_list.approve', 'inpatient.priority_list.publish', 'inpatient.assignment.manage'],
      leads: ['lead.read', 'lead.create', 'lead.update', 'lead.assign', 'lead.activity.create', 'reception.read', 'reception.create', 'intake.operator.create', 'call24.intake.create'],
      history: ['audit.read'],
      pharmacy: ['pharmacy.read', 'pharmacy.prescribe'],
    };
    for (const [page, permissions] of Object.entries(pageRules)) {
      for (const item of document.querySelectorAll(`[data-page="${page}"]`)) {
        if (item.dataset.p1OriginalHidden === undefined) item.dataset.p1OriginalHidden = item.hidden ? '1' : '0';
        const allowed = permissions.some((permission) => can(permission));
        item.hidden = allowed ? item.dataset.p1OriginalHidden === '1' : true;
      }
    }
    if (window.moritonUatAuth) {
      const uatPageRules = {
        dashboard: ['branch.read'], register: ['registry.create', 'registry.read'],
        waiting: ['visit.read'], exam: ['screening.read', 'screening.review.read', 'clinical_note.draft.write'],
        planned: ['appointment.read', 'appointment.request', 'roster.read', 'roster.manage'],
        inpatient: ['inpatient.read', 'inpatient.manage', 'inpatient.assessment.create', 'inpatient.priority.review', 'inpatient.priority_list.generate', 'inpatient.priority_list.approve', 'inpatient.priority_list.publish', 'inpatient.assignment.manage'],
        pharmacy: ['pharmacy.read', 'pharmacy.prescribe'], leads: ['lead.read', 'lead.create', 'lead.update', 'lead.activity.create', 'reception.read', 'reception.create', 'intake.operator.create', 'call24.intake.create'],
        history: ['audit.read'],
      };
      for (const [page, permissions] of Object.entries(uatPageRules)) {
        const allowed = permissions.some((permission) => can(permission));
        const pageNode = $(`page-${page}`);
        if (pageNode) pageNode.hidden = !allowed;
        for (const item of document.querySelectorAll(`[data-page="${page}"]`)) item.hidden = !allowed;
      }
      for (const page of ['timesheet', 'lab', 'review', 'finance', 'kpi', 'report', 'admin']) {
        const pageNode = $(`page-${page}`); if (pageNode) pageNode.hidden = true;
        document.querySelectorAll(`[data-page="${page}"]`).forEach((item) => { item.hidden = true; });
      }
      document.querySelectorAll('#sb .sb-section:not(.p1-nav-group),#drawer .sb-section:not(.p1-nav-group)').forEach((heading) => {
        const list = heading.nextElementSibling;
        if (!list?.classList.contains('sb-list')) return;
        const hasVisible = [...list.querySelectorAll('.ni')].some((item) => !item.hidden);
        heading.hidden = !hasVisible; list.hidden = !hasVisible;
      });
    }
    for (const item of document.querySelectorAll('[data-page="leads"]')) {
      if (item.dataset.p1OriginalDisplay === undefined) item.dataset.p1OriginalDisplay = item.style.display;
      item.hidden = !canLeads;
      item.style.display = canLeads ? '' : 'none';
    }
    for (const [id, permission] of [['branch-form', 'branch.manage'],
      ['resource-form', 'demo.resource.create'], ['appointment-form', 'appointment.request'],
      ['roster-admin-area', 'roster.manage'], ['lead-form', 'lead.create'],
      ['lead-activity-form', 'lead.activity.create'], ['lead-intake-link-form', 'lead.update']]) $(id).hidden = !can(permission);
    $('lead-activity-form').hidden = !can('lead.activity.create') || !can('lead.read');
    $('lead-intake-link-form').hidden = !can('lead.update') || !can('lead.read') || !can('reception.read');
    const leadStepAccess = {
      intake: can('intake.operator.create') || can('call24.intake.create') || can('reception.read'),
      create: can('lead.create'),
      contact: can('lead.activity.create') && can('lead.read'),
      queue: can('lead.read'),
      link: can('lead.update') && can('lead.read') && can('reception.read'),
      timeline: can('lead.read'),
    };
    for (const [step, allowed] of Object.entries(leadStepAccess)) {
      const tab = document.querySelector(`[data-lead-step-button="${step}"]`);
      const view = document.querySelector(`[data-lead-step="${step}"]`);
      tab.hidden = !allowed;
      view.dataset.leadDenied = String(!allowed);
    }
    if (!leadStepAccess[activeLeadStep]) showLeadStep(Object.keys(leadStepAccess).find((step) => leadStepAccess[step]) || 'intake');
    window.p1OriginalRegistrationReady?.();
  }
  function restoreLegacyMenus() {
    for (const item of document.querySelectorAll('[data-p1-original-hidden]')) {
      item.hidden = item.dataset.p1OriginalHidden === '1';
      delete item.dataset.p1OriginalHidden;
    }
    for (const item of document.querySelectorAll('[data-p1-original-display]')) {
      item.style.display = item.dataset.p1OriginalDisplay;
      delete item.dataset.p1OriginalDisplay;
    }
  }
  async function loadBranch() {
    if (!can('branch.read')) return;
    const result = await client.request('/api/v1/branches/current'); profile = result.profile;
    $('branch-record').textContent = profile ? `${profile.display_name} (${profile.code}) · version ${profile.version}` : `Branch ${result.branch_id}: profile not yet recorded.`;
    $('branch-status').textContent = profile ? 'Branch profile is saved.' : 'Save this current-branch profile with branch.manage to make it available in the required intake branch list. This does not create a new operational branch.';
    branchTimezone = profile?.timezone_name || 'Asia/Ulaanbaatar';
    if (profile) { $('branch-form').elements.display_name.value = profile.display_name; $('branch-form').elements.code.value = profile.code; $('branch-form').elements.timezone_name.value = branchTimezone; }
  }
  function windowQuery() {
    const query = new URLSearchParams({ starts_at: iso($('window-start').value), ends_at: iso($('window-end').value) });
    if ($('appointment-status-filter').value) query.set('status', $('appointment-status-filter').value);
    if ($('appointment-service-filter').value) query.set('service_code', $('appointment-service-filter').value);
    if ($('appointment-practitioner-filter').value) query.set('practitioner_id', $('appointment-practitioner-filter').value);
    if ($('appointment-resource-filter').value) query.set('resource_id', $('appointment-resource-filter').value);
    return query;
  }
  function setCalendarWindow(kind) {
    if (kind === 'custom') return;
    const current = $('window-start').value ? new Date($('window-start').value) : new Date();
    const start = new Date(current.getFullYear(), current.getMonth(), current.getDate());
    let end;
    if (kind === 'week') {
      start.setDate(start.getDate() - ((start.getDay() + 6) % 7)); end = new Date(start); end.setDate(end.getDate() + 7);
    } else if (kind === 'month') {
      start.setDate(1); end = new Date(start.getFullYear(), start.getMonth() + 1, 1);
    } else end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 1);
    const localText = (value) => `${value.getFullYear()}-${String(value.getMonth()+1).padStart(2,'0')}-${String(value.getDate()).padStart(2,'0')}T${String(value.getHours()).padStart(2,'0')}:${String(value.getMinutes()).padStart(2,'0')}`;
    $('window-start').value = localText(start); $('window-end').value = localText(end);
  }
  async function loadSchedule() {
    const query = windowQuery();
    let horseNames = new Map();
    let rosterPeople = [], rosterResources = [];
    if (can('registry.read')) {
      const horses = await client.request('/api/v1/horses?limit=100');
      horseNames = new Map(horses.items.map((row) => [row.id, row.name]));
      for (const select of document.querySelectorAll('[data-horses]')) options(select, horses.items, (row) => row.name);
    }
    if (can('roster.read')) {
      const roster = await client.request('/api/v1/roster?' + query);
      rosterPeople = roster.practitioners.filter((row) => row.active); rosterResources = roster.resources.filter((row) => row.active);
      options($('appointment-resource'), roster.resources.filter((row) => row.active), (row) => `${row.name} · ${row.resource_type}`);
      options($('appointment-practitioner'), roster.practitioners.filter((row) => row.active), (row) => row.display_name);
      const selectedVet = $('appointment-practitioner-filter').value;
      $('appointment-practitioner-filter').replaceChildren(new Option('All veterinarians', ''));
      roster.practitioners.filter((row) => row.active).forEach((row) => $('appointment-practitioner-filter').add(new Option(row.display_name, row.id)));
      $('appointment-practitioner-filter').value = selectedVet;
      const selectedResource = $('appointment-resource-filter').value;
      $('appointment-resource-filter').replaceChildren(new Option('All resources', ''));
      roster.resources.filter((row) => row.active).forEach((row) => $('appointment-resource-filter').add(new Option(`${row.name} · ${row.resource_type}`, row.id)));
      $('appointment-resource-filter').value = selectedResource;
      $('appointment-practitioner').add(new Option('Assign later', ''), 0);
      options($('appointment-supporting-staff'), roster.practitioners.filter((row) => row.active), (row) => row.display_name);
      options($('roster-qual-practitioner'), roster.practitioners.filter((row) => row.active), (row) => row.display_name);
      options($('roster-shift-practitioner'), roster.practitioners.filter((row) => row.active), (row) => row.display_name);
      const names = new Map(roster.practitioners.map((row) => [row.id, row.display_name]));
      table('roster-records', ['Practitioner', 'Recorded qualifications', 'Shifts in window'], roster.practitioners.map((row) => [names.get(row.id),
        roster.qualifications.filter((q) => q.practitioner_id === row.id).map((q) => `${q.code} (${q.valid_from} – ${q.valid_until || 'open'})`).join('; '),
        roster.shifts.filter((s) => s.practitioner_id === row.id).map((s) => `${s.kind || 'CLINIC'} ${s.status}: ${s.starts_at} – ${s.ends_at}`).join('; ')]));
    }
    if (can('appointment.read') || can('roster.manage')) {
      const config = await client.request('/api/v1/appointment-configuration');
      branchTimezone = config.timezone || 'Asia/Ulaanbaatar';
      $('branch-form').elements.timezone_name.value = branchTimezone;
      options($('appointment-service'), config.services.filter((row) => row.active), (row) => `${row.display_name} · ${row.duration_minutes + row.preparation_minutes + row.recovery_minutes} min`, (row) => row.code);
      const selectedService = $('appointment-service-filter').value;
      $('appointment-service-filter').replaceChildren(new Option('All services', ''));
      config.services.filter((row) => row.active).forEach((row) => $('appointment-service-filter').add(new Option(row.display_name, row.code)));
      $('appointment-service-filter').value = selectedService;
      const configRows = [];
      config.services.forEach((row) => {
        const actions = element('div'); actions.className = 'actions';
        if (can('roster.manage')) {
          actions.append(button('Edit', async () => {
            const answers = await actionDialog('Edit service booking rules', [
              { name: 'display_name', label: 'Service name', value: row.display_name, required: true, maxLength: 160 },
              { name: 'duration_minutes', label: 'Duration (minutes)', type: 'number', value: row.duration_minutes, required: true },
              { name: 'preparation_minutes', label: 'Preparation buffer (minutes)', type: 'number', value: row.preparation_minutes, required: true },
              { name: 'recovery_minutes', label: 'Recovery buffer (minutes)', type: 'number', value: row.recovery_minutes, required: true },
              { name: 'preparation_instructions', label: 'Preparation instructions', type: 'textarea', value: row.preparation_instructions || '' },
              { name: 'qualification_codes', label: 'Required qualification codes (comma separated)', value: row.qualification_codes.join(',') },
              { name: 'required_resource_type', label: 'Required resource type (blank for none)', value: row.required_resource_type || '' },
            ], 'Save rules');
            if (!answers) return false;
            await client.request(`/api/v1/appointment-configuration/service/${row.id}`, { method: 'PATCH', body: {
              expected_version: row.version, display_name: answers.display_name, duration_minutes: Number(answers.duration_minutes),
              preparation_minutes: Number(answers.preparation_minutes), recovery_minutes: Number(answers.recovery_minutes),
              preparation_instructions: answers.preparation_instructions,
              qualification_codes: answers.qualification_codes.split(',').map((item) => item.trim()).filter(Boolean),
              required_resource_type: answers.required_resource_type,
            } }); await loadSchedule(); message('Service rules updated and audited.');
          }));
          actions.append(button(row.active ? 'Deactivate' : 'Activate', async () => {
            await client.request(`/api/v1/appointment-configuration/service/${row.id}`, { method: 'PATCH', body: { active: !row.active, expected_version: row.version } });
            await loadSchedule(); message('Service availability updated.');
          }));
        }
        configRows.push(['Service', `${row.code} · ${row.display_name} · ${row.duration_minutes}+${row.preparation_minutes}+${row.recovery_minutes} min · qualifications: ${row.qualification_codes.join(', ') || 'none'} · resource: ${row.required_resource_type || 'none'} · approval: ${row.assignment_approval_required ? 'required' : 'not required'} · instructions: ${row.preparation_instructions || 'none'}`, row.active ? 'Active' : 'Inactive', actions]);
      });
      config.working_hours.forEach((row) => {
        const actions = element('div'); actions.className = 'actions';
        if (can('roster.manage')) actions.append(button('Set effective end', async () => {
          const answers = await actionDialog('Set working-hours end date', [
            { name: 'effective_until', label: 'Last date this rule applies', type: 'date', value: row.effective_until || '', required: true },
          ]);
          if (!answers) return false;
          await client.request(`/api/v1/appointment-configuration/working-hours/${row.id}`, { method: 'PATCH', body: { effective_until: answers.effective_until, expected_version: row.version } });
          await loadSchedule(); message('Working-hours effective date updated and audited.');
        }));
        configRows.push(['Hours', `${['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'][row.weekday]} · ${row.closed ? 'Closed' : `${row.opens_at}–${row.closes_at}`} · ${row.effective_from || 'always'} to ${row.effective_until || 'open-ended'}`, `${row.version}`, actions]);
      });
      configRows.push(['Timezone', config.timezone, config.timezone_is_default ? 'Default; verify branch' : 'Configured', 'Set in branch profile']);
      table('appointment-config-records', ['Rule', 'Configuration', 'State', 'Actions'], configRows);
    }
    if (can('appointment.read')) {
      const result = await client.request('/api/v1/appointments?' + query);
      if (result.workload?.length) $('schedule-status').textContent = `Workload in selected window: ${result.workload.map((row) => `${row.practitioner_name || row.practitioner_id} ${row.appointments} appointments / ${row.scheduled_minutes} min${row.remaining_shift_minutes === null ? '' : ` / ${row.remaining_shift_minutes} shift min left`}${row.over_capacity ? ' OVER CAPACITY' : ''}`).join(' · ')}`;
      table('appointment-records', ['Reference', 'Horse', 'Service / setting', 'Owner / presenter / vet / support', 'Window', 'Status/version', 'Conflict warnings', 'Sync', 'Actions'], result.items.map((row) => {
        const actions = element('div'); actions.className = 'actions';
        const warningLabel = (warning) => {
          const labels = { horse: 'horse overlap', practitioner: 'vet overlap', resource: 'room/equipment overlap',
            supporting_staff: 'supporting staff overlap', owner_overlap: 'owner overlap', field_travel: 'field travel buffer', workload: 'daily workload above default 8-hour soft limit' };
          const description = (warning.conflict_types || []).map((kind) => labels[kind] || kind).join(', ');
          return `${description}${warning.appointment_id ? ` with ${warning.appointment_id.slice(0, 8)}` : ''}`;
        };
        const mutate = (action) => async () => {
          const body = { action, expected_version: row.version };
          if (action === 'cancel') {
            const answers = await actionDialog('Cancel appointment', [
              { name: 'reason', label: 'Reason for cancellation', required: true, maxLength: 1000,
                placeholder: 'Enter why this appointment is being cancelled.' },
              { name: 'requester', label: 'Who requested cancellation?', required: true, maxLength: 200 },
              { name: 'outcome', label: 'Cancellation outcome', type: 'select', required: true,
                options: [{ value: 'CANCELLED', label: 'Cancelled; follow-up required' },
                  { value: 'CLOSED_NOT_PROCEEDING', label: 'Closed — not proceeding' }] },
            ], 'Cancel appointment');
            if (!answers) return false;
            body.reason = answers.reason; body.requester = answers.requester; body.outcome = answers.outcome;
          }
          if (action === 'reschedule') {
            const answers = await actionDialog('Reschedule appointment', [
              { name: 'reason', label: 'Reason for rescheduling', required: true, maxLength: 1000,
                placeholder: 'Enter why this appointment is being rescheduled.' },
              { name: 'starts_at', label: 'New start (branch local time)', type: 'datetime-local',
                value: localValue(new Date(row.starts_at)), required: true },
              { name: 'ends_at', label: 'New end (branch local time)', type: 'datetime-local',
                value: localValue(new Date(row.ends_at)), required: true },
            ], 'Save new time');
            if (!answers) return false;
            body.reason = answers.reason; body.starts_at = iso(answers.starts_at); body.ends_at = iso(answers.ends_at);
          }
          if (action === 'complete') {
            const answers = await actionDialog('Complete visit', [
              { name: 'disposition', label: 'Visit outcome', type: 'select', required: true,
                help: 'Inpatient admission creates or links an active inpatient episode for this horse.',
                options: [{ value: '', label: 'Choose an outcome…' }, { value: 'NO_FOLLOW_UP', label: 'Complete; no follow-up' },
                  { value: 'CONTACT_REQUIRED', label: 'Contact required' }, { value: 'APPOINTMENT_REQUIRED', label: 'Appointment required' },
                  ...(can('inpatient.manage') && can('inpatient.read') ? [{ value: 'INPATIENT', label: 'Inpatient admission' }] : []),
                  { value: 'REFERRED', label: 'Referred elsewhere' }] },
              { name: 'notes', label: 'Completion notes', type: 'textarea', maxLength: 4000 },
              { name: 'follow_up_due_at', label: 'Follow-up due (branch local time; required for contact/appointment follow-up)',
                type: 'datetime-local', value: localValue(new Date(Date.now() + 24 * 60 * 60 * 1000)) },
            ], 'Complete visit');
            if (!answers) return false;
            body.disposition = answers.disposition; body.notes = answers.notes;
            if (['CONTACT_REQUIRED', 'APPOINTMENT_REQUIRED'].includes(body.disposition)) {
              if (!answers.follow_up_due_at) throw new Error('A follow-up due date is required for this outcome.');
              body.follow_up_due_at = iso(answers.follow_up_due_at);
            }
          }
          if (action === 'no_show') {
            const answers = await actionDialog('Record no-show', [{ name: 'notes', label: 'No-show notes', type: 'textarea', maxLength: 4000 }], 'Record no-show');
            if (!answers) return false;
            body.notes = answers.notes;
          }
          await client.request(`/api/v1/appointments/${row.id}/actions`, { method: 'POST', body });
          await loadSchedule(); message(`Appointment ${action} saved with audit history.`);
        };
        if (row.status === 'REQUESTED' && can('appointment.confirm')) actions.append(button('Confirm', mutate('confirm')));
        if (row.status === 'CONFIRMED' && can('appointment.arrive')) {
          if (can('visit.create') && can('visit.arrive')) actions.append(button('Check in & create visit', mutate('check_in')));
          else actions.append(button('Record arrival only', mutate('arrive')));
        }
        if (row.status === 'ARRIVED' && can('appointment.start')) actions.append(button('Start visit', mutate('start')));
        if (['ARRIVED', 'IN_PROGRESS'].includes(row.status) && can('appointment.complete')) actions.append(button('Complete visit', mutate('complete')));
        if (row.status === 'CONFIRMED' && can('appointment.no_show')) actions.append(button('Record no-show', mutate('no_show')));
        if (row.assignment_pending && can('appointment.assignment_approve')) {
          actions.append(button('Approve assignment', async () => {
            const answers = await actionDialog('Approve veterinarian assignment', [{ name: 'reason', label: 'Approval reason', required: true, maxLength: 1000 }], 'Approve');
            if (!answers) return false;
            await client.request(`/api/v1/appointments/${row.id}/actions`, { method: 'POST', body: { action: 'approve_assignment', decision: 'approve', reason: answers.reason, expected_version: row.version } });
            await loadSchedule(); message('Veterinarian assignment approved and audited.');
          }));
          actions.append(button('Reject assignment', async () => {
            const answers = await actionDialog('Reject veterinarian assignment', [{ name: 'reason', label: 'Rejection reason', required: true, maxLength: 1000 }], 'Reject assignment');
            if (!answers) return false;
            await client.request(`/api/v1/appointments/${row.id}/actions`, { method: 'POST', body: { action: 'approve_assignment', decision: 'reject', reason: answers.reason, expected_version: row.version } });
            await loadSchedule(); message('Assignment rejected and returned to the unassigned queue.');
          }));
        }
        if (['REQUESTED', 'CONFIRMED'].includes(row.status) && can('appointment.assign')) {
          const staff = element('select'); staff.className = 'inp'; staff.add(new Option('Select veterinarian', ''));
          rosterPeople.forEach((person) => staff.add(new Option(person.display_name, person.id)));
          if (row.practitioner_id) staff.value = row.practitioner_id;
          const resource = element('select'); resource.className = 'inp'; resource.add(new Option('No room/equipment', ''));
          rosterResources.forEach((item) => resource.add(new Option(`${item.name} · ${item.resource_type}`, item.id)));
          if (row.resource_id) resource.value = row.resource_id;
          actions.append(staff, resource, button('Assign / reassign', async () => {
            const answers = await actionDialog('Assign or reassign veterinarian', [{ name: 'reason', label: 'Reason', required: true, maxLength: 1000 }], 'Save assignment');
            if (!answers) return false;
            await client.request(`/api/v1/appointments/${row.id}/actions`, { method: 'POST', body: {
              action: 'assign', practitioner_id: staff.value || null, resource_id: resource.value || null,
              expected_version: row.version, reason: answers.reason,
            } });
            await loadSchedule(); message('Assignment saved; the service may require Head Doctor approval.');
          }));
        }
        if (['REQUESTED', 'CONFIRMED'].includes(row.status)) for (const [action, label] of [['reschedule', 'Reschedule'], ['cancel', 'Cancel']]) if (can('appointment.' + action)) actions.append(button(label, mutate(action)));
        return [row.reference_number || row.id, horseNames.get(row.horse_id) || row.horse_id,
          [(row.service_codes || [row.service_code]).filter(Boolean).join(' + ') || 'Service not specified', row.care_setting, row.arrival_type, row.urgency,
            row.owner_name && `Owner ${row.owner_name}`, row.presenter_name && `Presenter ${row.presenter_name}`, row.referring_vet && `Referrer ${row.referring_vet}`].filter(Boolean).join(' · '),
          [row.practitioner_name && `Vet ${row.practitioner_name}`, ...(row.supporting_staff_names || []).map((name) => `Support ${name}`)].filter(Boolean).join(' · ') || '—',
          `${row.starts_at} – ${row.ends_at}`, `${row.status} / ${row.version}`,
          row.conflict_warnings?.length ? row.conflict_warnings.map(warningLabel).join('; ') : 'None',
          row.sync_state, actions];
      }));
      const followups = await client.request('/api/v1/appointment-follow-ups');
      table('appointment-follow-ups', ['Appointment', 'Horse', 'Disposition', 'Due', 'Owner', 'Action'], (followups.items || []).map((item) => {
        const actions = element('div'); actions.className = 'actions';
        if (can('appointment.complete')) actions.append(button('Complete follow-up', async () => {
          const answers = await actionDialog('Complete follow-up', [{ name: 'reason', label: 'Completion note / reason', required: true, maxLength: 1000 }], 'Complete follow-up');
          if (!answers) return false;
          await client.request(`/api/v1/appointments/${item.appointment.id}/actions`, { method: 'POST', body: {
            action: 'follow_up_complete', expected_version: item.appointment.version, reason: answers.reason,
          } });
          await loadSchedule(); message('Follow-up completed and recorded in audit history.');
        }));
        return [item.appointment.reference_number || item.appointment.id, item.horse_name,
          item.disposition || item.appointment.status, item.due_at, item.owner_name || item.owner_id || 'Unassigned', actions];
      }));
    }
    if (can('lead.read') || can('lead.create') || can('lead.update') || can('lead.activity.create')) await loadLeadManagement();
  }

  const inpatientDailyLabels = {
    daily_treatment_notes: 'Daily treatment notes', current_clinical_condition: 'Current clinical condition',
    treatment_changes: 'Treatment changes', changes_since_previous_assessment: 'Changes since previous assessment',
    p1_p2_monitoring_confirmation: 'Treatment monitoring and confirmation for P1–P2',
    response_to_treatment: 'Response to treatment', latest_observations_vital_signs: 'Latest observations and vital signs',
    surgery_procedure_details: 'Surgery/procedure date and postoperative symptoms', respiratory_status: 'Respiratory status',
    cardiovascular_status: 'Cardiovascular status', neurological_status: 'Neurological status', mobility_status: 'Mobility status',
    gastrointestinal_status: 'Gastrointestinal status', infectious_isolation_status: 'Infectious disease/isolation status',
    foal_pregnancy_postpartum_status: 'Foal, pregnancy, or postpartum status',
    continuous_treatment_monitoring_frequency: 'Continuous treatment and monitoring frequency',
    next_treatment_scheduled_time: 'Next treatment and scheduled time',
    surgery_diagnostics_scheduled_tomorrow: 'Surgery or diagnostics scheduled for tomorrow', repeat_tests: 'Repeat tests',
    pending_urgent_test_results: 'Pending urgent test results', duty_veterinarian_handover_notes: 'Duty veterinarian handover notes',
    discharge_readiness: 'Readiness for discharge', owner_update_contact_record: 'Owner update/contact record',
    treating_veterinarian_recommended_priority: 'Priority recommended by treating veterinarian',
  };
  const inpatientRuleLabels = {
    difficulty_breathing_or_oxygen: 'Difficulty breathing or oxygen required', cardiovascular_unstable: 'Cardiovascular function unstable',
    cannot_stand_or_severe_neurological: 'Cannot stand or severe neurological disorder',
    serious_infectious_isolation: 'Serious condition under infectious isolation', critical_or_premature_foal: 'Critically ill or premature foal',
    foal_bottle_feeding: 'Foal requires bottle feeding', major_injury: 'Fracture, severe wound, or major injury',
    continuous_critical_treatment: 'Continuous critical treatment required', life_threatening_or_clinically_unstable: 'Life-threatening or clinically unstable',
    major_emergency_surgery_within_five_days: 'Within five days after emergency/major surgery',
    minor_or_scheduled_surgery: 'Minor or scheduled surgery', high_risk_mare_or_postpartum_complication: 'High-risk mare/postpartum complication',
    acute_colic_or_related_severe_condition: 'Acute colic or related severe condition', hourly_treatment_or_observation: 'Hourly treatment/observation',
    treatment_every_two_to_four_hours: 'Treatment/observation every 2–4 hours', urgent_test_result_may_change_treatment: 'Urgent test result may change treatment',
    once_or_twice_daily_treatment: 'Treatment once or twice daily', surgery_tomorrow: 'Surgery scheduled tomorrow',
    diagnostic_procedure_tomorrow: 'Diagnostic procedure scheduled tomorrow', stable_routine_inpatient: 'Stable inpatient receiving routine care',
    stable_isolated_routine_treatment: 'Stable isolated horse needing routine treatment',
    clinically_stable_awaiting_discharge: 'Clinically stable and awaiting discharge', sudden_fever: 'Sudden fever',
    sudden_temperature_change: 'Sudden temperature increase or decrease since last assessment',
    increased_respiratory_rate: 'Increased respiratory rate', increased_heart_rate: 'Increased heart rate',
    irregular_heart_rhythm: 'Irregular heart rhythm', reduced_appetite: 'Reduced appetite',
    dehydration: 'Dehydration', increased_discomfort: 'Increased discomfort', reduced_movement: 'Reduced movement',
    clinically_stable: 'Clinically stable for downgrade observation',
  };
  function addInpatientField(container, label, name, type = 'textarea', options = []) {
    const field = element('div'); field.className = 'fld';
    const caption = element('label', label); caption.htmlFor = `inpatient-field-${name}`; field.append(caption);
    let input;
    if (type === 'select') {
      input = element('select'); input.className = 'inp'; input.add(new Option('Select an option', ''));
      options.forEach(([value, text]) => input.add(new Option(text, value)));
    } else if (type === 'textarea') {
      input = element('textarea'); input.className = 'inp'; input.rows = 2; input.placeholder = 'Enter value or N/A with reason';
    } else {
      input = element('input'); input.className = 'inp'; input.type = type;
      if (type === 'number') input.min = '0';
    }
    input.id = `inpatient-field-${name}`; input.name = name;
    if (type !== 'checkbox') input.required = true;
    field.append(input); container.append(field); return input;
  }
  function buildInpatientAssessmentForm() {
    const daily = $('inpatient-assessment-daily-fields');
    if (daily.dataset.ready) return;
    for (const [key, label] of Object.entries(inpatientDailyLabels)) {
      const type = key === 'treating_veterinarian_recommended_priority' ? 'select' : 'textarea';
      const input = addInpatientField(daily, label, `daily:${key}`, type,
        type === 'select' ? [['P1','P1 — Critical'], ['P2','P2 — Urgent'], ['P3','P3 — Scheduled'], ['P4','P4 — Routine']] : []);
      if (type === 'select') input.required = true;
    }
    const rules = $('inpatient-assessment-rule-fields');
    addInpatientField(rules, 'Respiratory rate (per minute)', 'rule:respiratory_rate', 'number');
    addInpatientField(rules, 'Heart rate (per minute)', 'rule:heart_rate', 'number');
    addInpatientField(rules, 'Temperature (°C)', 'rule:temperature_c', 'number');
    addInpatientField(rules, 'Mucous membranes', 'rule:mucous_membranes', 'select',
      [['normal','Normal'],['pale','Excessively pale'],['red','Excessively red'],['yellow','Yellow'],['other_abnormal','Other abnormal']]);
    for (const [key, label] of Object.entries(inpatientRuleLabels)) {
      const field = element('div'); field.className = 'fld';
      const caption = element('label', label); const input = element('input'); input.type = 'checkbox';
      input.name = `rule:${key}`; caption.prepend(input); field.append(caption); rules.append(field);
    }
    daily.dataset.ready = '1';
  }
  async function loadInpatientPriority() {
    if (!can('inpatient.read')) {
      $('inpatient-priority-status').textContent = 'This workflow requires the inpatient.read permission to display branch-scoped episodes.';
      return;
    }
    buildInpatientAssessmentForm();
    const result = await client.request('/api/v1/inpatient/episodes');
    inpatientEpisodes = result.items;
    table('inpatient-priority-records', ['Horse / location', 'Priority', 'Latest recommendation', 'Flags', 'Actions'], result.items.map((row) => {
      const actions = element('div'); actions.className = 'actions';
      if (can('inpatient.assessment.create')) actions.append(button('Daily assessment', async () => {
        $('inpatient-assessment-episode').replaceChildren(new Option('Select inpatient episode', ''));
        inpatientEpisodes.forEach((episode) => $('inpatient-assessment-episode').add(new Option(`${episode.horse_name} · ${episode.location || 'No location'}`, episode.id)));
        $('inpatient-assessment-episode').value = row.id;
        $('inpatient-assessment-form').hidden = false;
        await loadInpatientAssessments(row.id);
        $('inpatient-assessment-form').scrollIntoView({ behavior: 'smooth', block: 'start' });
      }));
      if (can('inpatient.assignment.manage')) actions.append(button('Assign veterinarian', async () => {
        const suggestions = await client.request(`/api/v1/inpatient/episodes/${row.id}/assignment-suggestions`);
        if (!suggestions.items.length) { message('No veterinarian is on shift now.'); return; }
        const answers = await actionDialog('Assign veterinarian', [{ name: 'practitioner_id', label: 'Suggested veterinarian', type: 'select', required: true,
          options: [{ value: '', label: 'Choose a veterinarian…' }, ...suggestions.items.map((item) => ({
            value: item.practitioner_id, label: `${item.display_name}${item.continuity_match ? ' · current veterinarian' : ''} · active inpatients ${item.active_inpatient_count} · upcoming appointments ${item.upcoming_appointment_count}${item.eligible ? '' : ' · missing required qualification'}`,
          }))] }, { name: 'reason', label: 'Assignment reason', maxLength: 1000 }], 'Assign');
        if (!answers) return false;
        const practitioner = suggestions.items.find((item) => item.practitioner_id === answers.practitioner_id);
        if (!practitioner) return;
        if (!practitioner.eligible) { message('This veterinarian is missing a configured required qualification.'); return; }
        await client.request(`/api/v1/inpatient/episodes/${row.id}/assignment`, { method: 'POST', body: { practitioner_id: practitioner.practitioner_id, expected_version: row.version, reason: answers.reason } });
        await loadInpatientPriority(); message(`Assigned ${practitioner.display_name}.`);
      }));
      const assessment = row.latest_assessment;
      if (assessment && can('inpatient.priority.review') && !assessment.confirmed_priority) actions.append(button('Review priority', async () => {
        const answers = await actionDialog('Review inpatient priority', [
          { name: 'priority', label: `Priority (recommended: ${assessment.recommended_priority})`, type: 'select', required: true,
            value: assessment.recommended_priority, options: ['P1','P2','P3','P4'].map((value) => ({ value, label: value })) },
          { name: 'reason', label: 'Reason if changing the recommendation', type: 'textarea', maxLength: 1000 },
        ], 'Record review');
        if (!answers) return false;
        const value = answers.priority;
        if (value !== assessment.recommended_priority && !answers.reason) throw new Error('Enter a reason when overriding the recommendation.');
        await client.request(`/api/v1/inpatient/assessments/${assessment.id}/review`, { method: 'POST', body: { priority: value, reason: answers.reason } });
        await loadInpatientPriority(); message('Veterinarian priority decision recorded and audited.');
      }));
      if (can('inpatient.flags.chief_veterinarian') || can('inpatient.flags.manage')) actions.append(button('Edit commercial flags', async () => {
        const answers = await actionDialog('Edit commercial flags', [{ name: 'flags', label: 'Flags (comma separated)', value: row.commercial_flags.join(','),
          help: 'Supported examples: PUREBRED, RACEHORSE, VIP_OWNER.' }]);
        if (!answers) return false;
        const flags = answers.flags.split(',').map((flag) => flag.trim().toUpperCase()).filter(Boolean);
        await client.request(`/api/v1/inpatient/episodes/${row.id}/actions`, { method: 'POST', body: {
          action: 'commercial_flags', flags, expected_version: row.version,
        } });
        await loadInpatientPriority(); message('Commercial/VIP flags updated and audited; clinical priority ordering is unchanged.');
      }));
      if (can('inpatient.manage') && row.status === 'ACTIVE') actions.append(button('Discharge', async () => {
        if (!await confirmDialog('Record discharge', `Record discharge for ${row.horse_name}?`, 'Discharge')) return;
        await client.request(`/api/v1/inpatient/episodes/${row.id}/actions`, { method: 'POST', body: { action: 'discharge', expected_version: row.version } });
        await loadInpatientPriority(); message('Discharge recorded and audited.');
      }));
      return [`${row.horse_name}${row.location ? ` · ${row.location}` : ''}`, row.priority || 'Unassessed',
        assessment ? `${assessment.recommended_priority}${assessment.confirmed_priority ? ` → ${assessment.confirmed_priority} confirmed` : ' · awaiting veterinarian review'} · ${assessment.recommendation_reasons.join('; ')}` : 'No assessment; no temporary priority assigned',
        row.commercial_flags.join(', ') || 'None (does not affect clinical order)', actions];
    }));
    $('inpatient-priority-status').textContent = result.items.length
      ? `${result.items.length} active inpatient episode(s). List refreshes from the latest assessment; recommendations are not final until vet review.`
      : 'No active inpatient episodes in this branch.';
    // The older Mongolian inpatient census is backed by the prototype's local
    // storage, while these episodes are persisted by the clinical API. Keep the
    // page summary and navigation badges aligned with the authoritative API
    // count, and label the lower local-record module separately in the UI.
    const apiCount = result.items.filter((row) => row.status === 'ACTIVE').length;
    if ($('inp-sub')) $('inp-sub').textContent = `${apiCount} active clinical API episode(s) · see the branch-scoped list above; the legacy local inpatient records below are separate.`;
    for (const badgeId of ['bdg-i', 'bdg-i2']) if ($(badgeId)) $(badgeId).textContent = String(apiCount);
    $('inpatient-generate-priority-list').hidden = !can('inpatient.priority_list.generate');
    const listResult = await client.request('/api/v1/inpatient/priority-lists');
    const lists = listResult.items;
    table('inpatient-priority-list-records', ['Service date', 'Revision', 'State', 'Blockers / notes', 'Actions'], lists.map((list) => {
      const actions = element('div'); actions.className = 'actions';
      if (list.status === 'PENDING_REVIEW' && can('inpatient.priority_list.approve')) actions.append(button('Approve list', async () => {
        await client.request(`/api/v1/inpatient/priority-lists/${list.id}/actions`, { method: 'POST', body: { action: 'approve', expected_version: list.version } });
        await loadInpatientPriority(); message('Priority list approved and audited.');
      }));
      if (list.status === 'APPROVED' && can('inpatient.priority_list.publish')) actions.append(button('Publish list', async () => {
        await client.request(`/api/v1/inpatient/priority-lists/${list.id}/actions`, { method: 'POST', body: { action: 'publish', expected_version: list.version } });
        await loadInpatientPriority(); message('List marked published; notification intent queued pending delivery configuration.');
      }));
      const blockers = list.blockers.map((item) => `${item.horse_name}: ${item.issue}`);
      const orderedItems = list.items.map((item) => `${item.horse_name} ${item.priority}${item.priority_confirmed ? ' confirmed' : ' unconfirmed'}; deterioration ${item.deterioration ? 'yes' : 'no'}; surgery tomorrow ${item.surgery_required_tomorrow ? 'yes' : 'no'}; transport ${item.transport_duration_minutes ?? 'not recorded'} min; pain ${item.pain_severity ?? 'not recorded'}`);
      const descriptions = [...blockers, ...orderedItems].join('; ') || 'No active inpatient cases';
      return [list.service_date, list.revision, list.status, descriptions, actions];
    }));
    $('inpatient-priority-list-status').textContent = lists.length
      ? `Assessment deadline ${listResult.assessment_deadline_local}; next-day list generation ${listResult.generation_time_local} branch local time. Latest state: ${lists[0].status}.`
      : `No list generated. Assessment deadline ${listResult.assessment_deadline_local}; next-day list generation ${listResult.generation_time_local} branch local time.`;
    if (can('inpatient.manage') && can('registry.read')) {
      const horses = await client.request('/api/v1/horses?limit=100');
      options($('inpatient-priority-horse'), horses.items, (horse) => `${horse.name}${horse.tamga ? ` · ${horse.tamga}` : ''}`);
    }
  }
  async function loadInpatientAssessments(episodeId) {
    const result = await client.request(`/api/v1/inpatient/episodes/${episodeId}/assessments`);
    table('inpatient-assessment-history', ['Date', 'Recommendation', 'Vet decision', 'Decision reason', 'Recommendation rationale', 'Reviewed by'], result.items.map((row) => [
      row.assessment_date, row.recommended_priority, row.confirmed_priority || 'Pending vet review',
      row.override_reason || 'No override', row.recommendation_reasons.join('; '), row.reviewed_by || '—',
    ]));
  }
  $('inpatient-priority-refresh').addEventListener('click', () => run(loadInpatientPriority));
  $('inpatient-generate-priority-list').addEventListener('click', () => run(async () => {
    const list = await client.request('/api/v1/inpatient/priority-lists', { method: 'POST', body: {} });
    await loadInpatientPriority();
    message(`Revision ${list.revision} generated for ${list.service_date}: ${list.status}${list.blockers.length ? ` (${list.blockers.length} blocker(s))` : ''}.`);
  }));
  form('inpatient-episode-form', async (data) => {
    const row = await client.request('/api/v1/inpatient/episodes', { method: 'POST', body: data });
    await loadInpatientPriority(); message(`Inpatient episode created for ${row.horse_name}. No priority is assigned until an assessment is recorded.`);
  });
  form('inpatient-assessment-form', async () => {
    const f = $('inpatient-assessment-form'); const data = new FormData(f);
    const episodeId = data.get('episode_id'), dailyFields = {}, ruleInputs = {};
    for (const [key, value] of data.entries()) {
      if (key.startsWith('daily:')) dailyFields[key.slice(6)] = String(value).trim();
      if (key.startsWith('rule:')) {
        const name = key.slice(5);
        if (['respiratory_rate','heart_rate','temperature_c','mucous_membranes'].includes(name)) {
          if (value !== '') ruleInputs[name] = ['respiratory_rate','heart_rate','temperature_c'].includes(name) ? Number(value) : String(value);
        } else ruleInputs[name] = true;
      }
    }
    for (const input of f.querySelectorAll('input[type="checkbox"][name^="rule:"]')) if (!input.checked) ruleInputs[input.name.slice(5)] = false;
    const row = await client.request(`/api/v1/inpatient/episodes/${episodeId}/assessments`, { method: 'POST', body: { clinical_data: { daily_fields: dailyFields, rule_inputs: ruleInputs } } });
    f.reset(); $('inpatient-assessment-form').hidden = true;
    await loadInpatientAssessments(episodeId); await loadInpatientPriority();
    message(`Assessment recorded. Advisory recommendation: ${row.recommended_priority}. Authorized veterinarian review is required.`);
  });

  const leadStatusLabels = {
    NEW: 'New', UNDER_REVIEW: 'Under review', CONTACT_ATTEMPTED: 'Contact attempted', CONTACTED: 'Contacted',
    APPOINTMENT_REQUIRED: 'Appointment required', APPOINTMENT_BOOKED: 'Appointment booked', ARRIVED: 'Arrived / checked in',
    VISIT_COMPLETED: 'Visit completed', FOLLOW_UP_REQUIRED: 'Follow-up required', FOLLOW_UP_BOOKED: 'Follow-up booked',
    CLOSED: 'Closed', ENQUIRY_ANSWERED: 'Enquiry answered', UNABLE_TO_CONTACT: 'Unable to contact',
    NOT_PROCEEDING: 'Customer not proceeding', REFERRED: 'Referred elsewhere', CANCELLED: 'Appointment cancelled',
    NO_SHOW: 'No-show', EMERGENCY: 'Emergency escalated', INPATIENT: 'Admitted as inpatient',
  };
  let leadRows = [], intakeRows = [], receptionRows = [], horseRows = [], leadEditableChoices = [], leadAssignees = [], branchChoices = [];
  let activeLeadStep = 'intake';
  function showLeadStep(step) {
    activeLeadStep = step;
    document.querySelectorAll('[data-lead-step]').forEach((view) => { view.hidden = view.dataset.leadStep !== step || view.dataset.leadDenied === 'true'; });
    document.querySelectorAll('[data-lead-step-button]').forEach((tab) => {
      const active = tab.dataset.leadStepButton === step;
      tab.classList.toggle('active', active); tab.setAttribute('aria-selected', String(active));
    });
  }
  function displayIntakeSource(source) {
    if (source === 'call24_operator' || source === 'caller_operator' || source === 'manual_operator') return 'Operator-entered intake';
    if (source === 'call24' || source === 'external_provider') return 'Imported intake';
    return source || 'Manual intake';
  }
  function prefillLeadFromIntake(task) {
    const form = $('lead-form');
    form.elements.contact_name.value = task.customer_name || '';
    form.elements.phone.value = mongolianNationalDigits(task.phone);
    form.elements.phone.dispatchEvent(new Event('input', { bubbles: true }));
    form.elements.requested_service.value = task.intake_details?.requested_service || '';
    form.elements.summary.value = task.summary || '';
    form.elements.request_type.value = 'UNCLASSIFIED';
    $('lead-intake-select').value = task.id;
    $('lead-form-validation').hidden = true;
    showLeadStep('create');
    const missing = [];
    if (!form.elements.phone.value.trim()) missing.push('Phone number');
    else if (!normalizeMongolianPhone(form.elements.phone.value)) missing.push('Valid Mongolian phone number (+976 plus 8 digits)');
    if (!form.elements.summary.value.trim()) missing.push('Request summary');
    if (missing.length) {
      const alert = $('lead-form-validation');
      alert.textContent = `Please complete the required field${missing.length > 1 ? 's' : ''}: ${missing.join(' and ')}.`;
      alert.hidden = false;
      window.alert(alert.textContent);
      form.elements[missing[0].includes('Phone') ? 'phone' : 'summary'].focus();
    }
  }
  function populateLeadChoices() {
    const list = leadRows || [];
    const appointmentLead = $('appointment-lead');
    if (appointmentLead) {
      const prior = appointmentLead.value; appointmentLead.replaceChildren(new Option('No linked lead', ''));
      list.forEach((row) => appointmentLead.add(new Option(`${row.contact_name || 'Unnamed contact'} · ${row.phone || row.id.slice(0, 8)}`, row.id)));
      if (list.some((row) => row.id === prior)) appointmentLead.value = prior;
    }
    for (const id of ['lead-activity-lead', 'lead-link-target', 'lead-timeline-lead']) {
      const select = $(id); if (select) options(select, list, (row) => `${row.contact_name || 'Unnamed contact'} · ${row.phone || row.id.slice(0, 8)} · ${leadStatusLabels[row.status] || row.status}`);
    }
    const hasVisibleLeads = can('lead.read') && list.length > 0;
    $('lead-activity-lead').disabled = !hasVisibleLeads;
    $('lead-activity-form').querySelector('button[type="submit"]').disabled = !hasVisibleLeads || !can('lead.activity.create');
    $('lead-contact-status').textContent = hasVisibleLeads
      ? 'Choose a lead and save an attempt to send it to the Clinical API.'
      : 'No readable leads are available yet; create a lead first or request lead.read.';
    $('lead-timeline-lead').disabled = !hasVisibleLeads;
    $('lead-timeline-load').disabled = !hasVisibleLeads;
    $('lead-timeline-status').textContent = hasVisibleLeads
      ? 'Select a lead and load its activity history.'
      : 'No readable leads are available for a timeline yet.';
    for (const id of ['lead-intake-select', 'lead-link-intake']) {
      const select = $(id); if (select) options(select, intakeRows, (row) => `${row.intake_id || row.id} · ${displayIntakeSource(row.source)} · ${row.customer_name || 'Unknown caller'} · ${row.phone || 'No phone'} · ${row.summary || ''}`);
    }
    const horseSelect = $('lead-horse-select');
    if (horseSelect) {
      const prior = horseSelect.value; horseSelect.replaceChildren(new Option('No horse linked yet', ''));
      horseRows.forEach((row) => horseSelect.add(new Option(`${row.name}${row.tamga ? ` · ${row.tamga}` : ''}`, row.id)));
      if (horseRows.some((row) => row.id === prior)) horseSelect.value = prior;
      horseSelect.disabled = !can('registry.read');
    }
  }
  async function showLeadTimeline(lead) {
    $('lead-timeline-lead').value = lead.id;
    const result = await client.request(`/api/v1/leads/${lead.id}/activities`);
      table('lead-timeline', ['Time', 'Activity', 'Staff member', 'Contact', 'Outcome / status', 'Notes / reason', 'Next action'], result.items.map((row) => [
      row.occurred_at, row.kind, row.actor_name || row.actor_id || 'System', row.channel || '—', row.outcome || [row.from_status, row.to_status].filter(Boolean).join(' → ') || '—',
      row.notes || (Object.keys(row.details || {}).length ? JSON.stringify(row.details) : '—'), [row.next_action, row.next_contact_at].filter(Boolean).join(' · ') || '—',
    ]));
    showLeadStep('timeline');
    $('lead-timeline-status').textContent = `Timeline loaded for ${lead.contact_name || lead.phone || 'selected lead'}.`;
  }
  async function reviewReceptionMatches(task) {
    const result = await client.request(`/api/v1/reception/tasks/${task.id}/matches`);
    const rows = [];
    for (const [kind, records] of Object.entries(result.matches || {})) {
      for (const record of records) rows.push([kind.replaceAll('_', ' '), record.name || '—', record.phone || '—', record.status || '—', record.match_reason]);
    }
    table('reception-match-review', ['Possible match type', 'Name', 'Phone', 'Status', 'Why shown'], rows);
    $('reception-match-review').prepend(element('p', 'Possible matches only. Confirm identity with the caller and staff records; this view never links, merges, or changes records.'));
  }
  async function loadLeadManagement() {
    if (!can('lead.read') && !can('lead.create') && !can('lead.update') && !can('lead.assign') && !can('lead.activity.create') && !can('reception.read') && !can('reception.create') && !can('intake.operator.create') && !can('call24.intake.create')) return;
    if (can('reception.read')) {
      const intakeQuery = new URLSearchParams();
      if ($('intake-search').value.trim()) intakeQuery.set('q', $('intake-search').value.trim());
      if ($('intake-status-filter').value) intakeQuery.set('status', $('intake-status-filter').value);
      if ($('intake-assignee-filter').value.trim()) intakeQuery.set('assigned_to', $('intake-assignee-filter').value.trim());
      if ($('intake-after-filter').value) intakeQuery.set('submitted_after', iso($('intake-after-filter').value));
      if ($('intake-before-filter').value) intakeQuery.set('submitted_before', iso($('intake-before-filter').value));
      if ($('intake-overdue-filter').value) intakeQuery.set('overdue', $('intake-overdue-filter').value);
      const tasks = await client.request('/api/v1/reception/tasks' + (intakeQuery.size ? `?${intakeQuery}` : ''));
      receptionRows = tasks.items || [];
      intakeRows = receptionRows.filter((row) => !row.lead_id);
      table('reception-intake-records', ['Intake ID', 'Source / submitted', 'Caller', 'Request details', 'Reception status', 'Lead', 'Actions'], receptionRows.map((row) => {
        const actions = element('div'); actions.className = 'actions';
        if (!row.assigned_to && can('reception.assign')) actions.append(button('Assign to me', async () => {
          await client.request(`/api/v1/reception/tasks/${row.id}/actions`, { method: 'POST', body: { action: 'assign', assigned_to: session.actor_id, expected_version: row.version } });
          await loadLeadManagement(); message('Intake assigned to you.');
        }));
        if (!row.lead_id && can('lead.create')) actions.append(button('Create lead', () => prefillLeadFromIntake(row)));
        actions.append(button('Review possible matches', () => reviewReceptionMatches(row)));
        return [row.intake_id || row.id, `${displayIntakeSource(row.source)} · ${row.created_at || row.id}`, `${row.customer_name || 'Unknown caller'} · ${row.phone || 'No phone'}`,
        [row.intake_details?.requested_service, row.summary, row.intake_details?.caller_address || row.intake_details?.branch_hint,
          row.intake_details?.province, row.intake_details?.district, row.intake_details?.horse_reference,
          row.intake_details?.microchip, row.intake_details?.preferred_at_local].filter(Boolean).join(' · ') || '—',
        row.status, row.lead_id || 'Not linked', actions];
      }));
    }
    const branchSelect = $('preferred-branch');
    try {
      if (!can('branch.read')) throw new Error('Your session needs branch.read to load the preferred branch list.');
      const result = await client.request('/api/v1/branches/choices');
      branchChoices = result.items || [];
      const prior = branchSelect.value;
      branchSelect.replaceChildren(new Option('-- Select --', ''));
      branchChoices.forEach((branch) => branchSelect.add(new Option(branch.name, branch.id)));
      if (branchChoices.some((branch) => branch.id === prior)) branchSelect.value = prior;
      branchSelect.disabled = !branchChoices.length;
      $('call-intake-form').querySelector('button[type="submit"]').disabled = !branchChoices.length;
      $('preferred-branch-status').textContent = branchChoices.length
        ? 'Choose the branch for this caller.'
        : 'No branch profile is available yet. Save the current branch profile from Dashboard using branch.manage, then return here.';
      if (!branchChoices.length) branchSelect.setCustomValidity('A preferred branch must be available before you can save this intake.');
      else branchSelect.setCustomValidity('');
    } catch (error) {
      branchChoices = [];
      branchSelect.replaceChildren(new Option('-- Select --', ''));
      branchSelect.disabled = true;
      $('call-intake-form').querySelector('button[type="submit"]').disabled = true;
      $('preferred-branch-status').textContent = error.message || 'Could not load the authorized branch list.';
      branchSelect.setCustomValidity('A preferred branch must be available before you can save this intake.');
    }
    if (can('registry.read')) {
      const horses = await client.request('/api/v1/horses?limit=100');
      horseRows = horses.items || [];
    } else horseRows = [];
    if (can('lead.read')) {
      const query = new URLSearchParams();
      if ($('lead-search').value.trim()) query.set('q', $('lead-search').value.trim());
      if ($('lead-status-filter').value) query.set('status', $('lead-status-filter').value);
      if ($('lead-overdue-filter').value) query.set('overdue', $('lead-overdue-filter').value);
      const result = await client.request('/api/v1/leads' + (query.size ? `?${query}` : ''));
      leadRows = result.items || [];
      leadEditableChoices = result.editable_status_choices || [];
      leadAssignees = can('lead.assign') ? (await client.request('/api/v1/leads/assignees')).items || [] : [];
      $('lead-assignee-note').textContent = can('lead.assign')
        ? 'Assignment candidates are active branch members with lead.read access. Add staff display names to their membership to show names here.'
        : 'Lead assignment is hidden unless the server grants lead.assign.';
      const selectedStatus = $('lead-status-filter').value;
      $('lead-status-filter').replaceChildren(new Option('All statuses', ''));
      (result.status_choices || []).forEach((choice) => $('lead-status-filter').add(new Option(choice.label, choice.value)));
      $('lead-status-filter').value = selectedStatus;
      $('lead-status').textContent = 'Showing branch-scoped leads.';
      table('lead-records', ['Lead ID / contact', 'Branch', 'Horse', 'Source', 'Status / attendance', 'Follow-up / age', 'Assigned staff', 'Service / request', 'Contact / next follow-up', 'Intakes / appointments', 'Closure reason', 'Actions'], leadRows.map((row) => {
        const actions = element('div'); actions.className = 'actions';
        if (can('lead.update') && leadEditableChoices.some((choice) => choice.value === row.status)) {
          const select = element('select'); select.className = 'inp';
          leadEditableChoices.forEach((choice) => select.add(new Option(choice.label, choice.value)));
          select.value = row.status;
          actions.append(select, button('Save status', async () => {
            const body = { status: select.value, expected_version: row.version };
            const answers = await actionDialog('Change lead status', [{ name: 'reason', label: 'Reason for this status change', type: 'textarea', required: true, maxLength: 1000 }], 'Save status');
            if (!answers) return false;
            body.reason = answers.reason;
            if (select.value === 'CLOSED') {
              body.closure_reason = body.reason;
              if (!body.closure_reason) throw new Error('A closure reason is required.');
            }
            await client.request(`/api/v1/leads/${row.id}`, { method: 'PATCH', body });
            await loadLeadManagement(); message('Lead status saved and recorded in its timeline.');
          }));
        } else if (can('lead.update')) actions.append(element('span', 'Status follows appointment/visit workflow or approved closure rules.'));
        if (can('lead.assign')) {
          const select = element('select'); select.className = 'inp';
          select.add(new Option('Unassigned', ''));
          leadAssignees.forEach((person) => select.add(new Option(`${person.display_name || person.actor_id} · ${(person.roles || []).join(', ')}`, person.actor_id)));
          if (row.assigned_to && leadAssignees.some((person) => person.actor_id === row.assigned_to)) select.value = row.assigned_to;
          actions.append(select, button('Assign', async () => {
            const answers = await actionDialog('Assign or reassign lead', [{ name: 'assignment_reason', label: 'Reason for this assignment or reassignment', type: 'textarea', required: true, maxLength: 1000 }], 'Save assignment');
            if (!answers) return false;
            await client.request(`/api/v1/leads/${row.id}`, { method: 'PATCH', body: { assigned_to: select.value, assignment_reason: answers.assignment_reason, expected_version: row.version } });
            await loadLeadManagement(); message('Lead assignment saved and recorded in the audit history.');
          }));
        }
        actions.append(button('View timeline', () => showLeadTimeline(row)));
        return [`${row.id} · ${row.contact_name || 'Unnamed contact'} · ${row.phone || 'No phone'}`, row.branch_name || row.branch_id || '—', row.horse_name || 'Unlinked', displayIntakeSource(row.source),
          `${leadStatusLabels[row.status] || row.status} · ${row.attendance_status || '—'}`,
          `${row.follow_up_status || (row.overdue_follow_up ? 'OVERDUE' : 'NONE')} · ${row.age_hours ?? '—'}h`, row.assigned_to_name || row.assigned_to || 'Unassigned',
          [row.request_type, row.requested_service, row.summary].filter(Boolean).join(' · ') || '—',
          `${row.last_contact_at || 'No contact recorded'} · ${row.overdue_follow_up ? 'OVERDUE: ' : ''}${row.next_contact_at || 'No follow-up date'}`,
          `${row.intake_count} intakes · ${row.appointment_count} appointments · ${row.contact_attempt_count} contacts`,
          [row.closure_reason, row.closed_by_name ? `Closed by ${row.closed_by_name}` : '', row.closed_at ? `at ${row.closed_at}` : '', row.reopened_at ? `Reopened ${row.reopened_at}` : ''].filter(Boolean).join(' · ') || '—', actions];
      }));
    }
    populateLeadChoices();
    $('lead-intake-select').disabled = !can('reception.read') || !intakeRows.length;
    $('lead-link-intake').disabled = !can('reception.read') || !intakeRows.length;
    const canLink = can('lead.update') && can('reception.read') && leadRows.length > 0 && intakeRows.length > 0;
    $('lead-link-target').disabled = !canLink;
    $('lead-link-intake').disabled = !canLink;
    $('lead-intake-link-form').querySelector('button[type="submit"]').disabled = !canLink;
    $('lead-link-status').textContent = canLink
      ? 'Choose a lead and an unlinked intake, then submit to record the link.'
      : 'Linking needs at least one readable lead and one unlinked intake, plus lead.update and reception.read.';
    if (!can('lead.read')) $('lead-records').replaceChildren(element('p', 'This session needs lead.read to view the lead queue. Create and contact actions are checked separately by the server.'));
    if (!can('reception.read')) $('lead-status').textContent += ' reception.read is needed to view and link reception intakes.';
  }
  async function loadAudit(next = false) {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(values($('audit-form')))) if (value.trim()) query.set(key, value.trim());
    if (next && cursor) query.set('cursor', cursor);
    const result = await client.request('/api/v1/audit-events?' + query);
    table('audit-records', ['Time', 'Action', 'Record', 'Actor', 'Details'], result.items.map((row) => [row.occurred_at, row.action, `${row.aggregate_type}: ${row.aggregate_id}`, row.actor_id, element('pre', JSON.stringify(row.details, null, 2))]));
    cursor = result.next_cursor; $('audit-next').hidden = !cursor;
  }
  async function loadP1Pharmacy() {
    if (!window.p1ClinicalApi?.connected || $('p1-pharmacy-area').hidden) return;
    const canRead = can('pharmacy.read');
    const canDraft = can('pharmacy.prescribe') && can('visit.read');
    $('p1-prescription-form').hidden = !canDraft;
    let visits = [];
    if (can('visit.read') && (canRead || canDraft)) {
      const visitResult = await client.request('/api/v1/visits');
      visits = visitResult.items || [];
    }
    if (canDraft) {
      const openVisits = visits.filter((row) => ['REGISTERED', 'ARRIVED', 'IN_PROGRESS'].includes(row.status));
      options($('p1-prescription-visit'), openVisits,
        (row) => `${row.slip_number} · ${row.horse?.name || row.horse_id} · ${row.status}`);
      $('p1-prescription-form').querySelector('button[type="submit"]').disabled = !openVisits.length;
    }
    if (!canRead) {
      $('p1-prescription-records').replaceChildren(element('p', 'This session needs pharmacy.read to view branch prescriptions. Draft creation, if enabled above, is checked separately by the server.'));
      $('p1-pharmacy-status').textContent = canDraft ? 'Draft capture is available. It does not reserve stock, dispense medicine, or write to Odoo.' : 'This session has no pharmacy read or draft permission.';
      return;
    }
    const result = await client.request('/api/v1/pharmacy/prescriptions');
    const visitById = new Map(visits.map((visit) => [visit.id, visit]));
    table('p1-prescription-records', ['Visit / horse', 'Prescription', 'Status / version', 'Verification', 'Medication details'],
      (result.items || []).map((row) => {
        const visit = visitById.get(row.visit_id);
        const detail = (row.lines || []).map((line) => `${line.medication_name} · ${line.prescribed_quantity} ${line.unit}${line.instructions ? ` · ${line.instructions}` : ''}`).join('; ');
        return [visit ? `${visit.slip_number} · ${visit.horse?.name || visit.horse_id}` : row.visit_id,
          row.id, `${row.status} · v${row.version}`, row.verified_at || 'Not verified', detail || '—'];
      }));
    $('p1-pharmacy-status').textContent = 'Showing Clinical API prescriptions for the server-authorized branch. Draft capture creates no stock reservation or Odoo transaction.';
  }
  async function loadVisits() {
    $('api-waiting-area').hidden = false;
    $('legacy-waiting-view').hidden = true;
    if (!can('visit.read')) {
      $('api-waiting-status').textContent = 'This session needs visit.read to display Clinical API visits. Ask the local administrator to add it, then reconnect.';
      $('api-visit-count').textContent = '—'; $('api-visit-records').replaceChildren(); return;
    }
    const result = await client.request('/api/v1/visits');
    const roster = can('roster.read') ? await client.request('/api/v1/roster?' + windowQuery()) : { practitioners: [] };
    const practitioners = roster.practitioners.filter((row) => row.active);
    const waiting = result.items.filter((row) => ['REGISTERED', 'ARRIVED'].includes(row.status));
    $('api-visit-count').textContent = waiting.length;
    $('w-sub').textContent = `${waiting.length} Clinical API visits waiting for examination`;
    $('api-waiting-status').textContent = 'Clinical API records for the authorized branch. Arrival and vet assignment actions are permission controlled.';
    table('api-visit-records', ['Visit', 'Horse', 'Owner', 'Status', 'Reception notes', 'Actions'], waiting.map((row) => {
      const actions = element('div'); actions.className = 'actions';
      if (row.status === 'REGISTERED' && can('visit.arrive')) actions.append(button('Record arrival', async () => {
        await client.request(`/api/v1/visits/${row.id}/arrival`, { method: 'POST', body: { expected_version: row.version } });
        await loadVisits();
      }));
      if (can('visit.assign') && practitioners.length) {
        const select = element('select'); select.className = 'inp';
        options(select, practitioners, (person) => person.display_name);
        if (row.assigned_practitioner_id) select.value = row.assigned_practitioner_id;
        actions.append(select, button(row.assigned_practitioner_id ? 'Reassign vet' : 'Assign vet', async () => {
          if (!select.value) throw new Error('Select a practitioner first.');
          await client.request(`/api/v1/visits/${row.id}/assignments`, { method: 'POST', body: { practitioner_id: select.value } });
          await loadVisits();
        }));
      }
      return [row.slip_number, row.horse?.name, row.owner?.display_name, row.status,
        row.reception?.summary, actions];
    }));
    if (can('reception.read')) {
      const inbox = await client.request('/api/v1/reception/tasks');
      const horses = can('registry.read') ? await client.request('/api/v1/horses?limit=100') : { items: [] };
      $('api-reception-count').textContent = inbox.items.length;
      table('api-reception-records', ['Source', 'Caller', 'Phone', 'Request', 'Status / review', 'Reception owner', 'Actions'], inbox.items.map((task) => {
        const actions = element('div'); actions.className = 'actions';
        if (can('reception.resolve')) {
          const label = element('select'); label.className = 'inp';
          [['possible_repeat','Possible repeat'],['correction','Correction'],['cancellation','Cancellation'],['general_enquiry','General enquiry'],['unrelated','Unrelated']]
            .forEach(([value, name]) => label.add(new Option(name, value)));
          if (task.review_label && task.review_label !== 'unreviewed') label.value = task.review_label;
          actions.append(label, button('Classify', async () => {
            const answers = await actionDialog('Classify intake', [{ name: 'reason', label: 'Why is this intake being classified?', type: 'textarea', required: true, maxLength: 1000 }]);
            if (!answers) return false;
            await client.request(`/api/v1/reception/tasks/${task.id}/actions`, { method: 'POST', body: {
              action: 'classify', label: label.value, reason: answers.reason, expected_version: task.version,
            } });
            await loadVisits();
          }));
          if (task.status !== 'resolved') actions.append(button('Resolve enquiry', async () => {
            if (!['general_enquiry', 'unrelated'].includes(label.value)) throw new Error('Choose General enquiry or Unrelated first.');
            const answers = await actionDialog('Resolve enquiry', [{ name: 'reason', label: `Reason for resolving this ${label.value.replace('_', ' ')}?`, type: 'textarea', required: true, maxLength: 1000 }], 'Resolve intake');
            if (!answers) return false;
            await client.request(`/api/v1/reception/tasks/${task.id}/actions`, { method: 'POST', body: {
              action: 'resolve_enquiry', outcome: label.value, reason: answers.reason, expected_version: task.version,
            } });
            await loadVisits();
          }));
        }
        if (!task.horse_id && can('reception.link') && horses.items.length) {
          const select = element('select'); select.className = 'inp'; options(select, horses.items, (horse) => horse.name);
          actions.append(select, button('Link selected horse', async () => {
            if (!select.value) throw new Error('Select the horse confirmed by staff.');
            await client.request(`/api/v1/reception/tasks/${task.id}/actions`, { method: 'POST', body: {
              action: 'link', horse_id: select.value, expected_version: task.version,
            } });
            await loadVisits();
          }));
        } else if (task.horse_id && !task.visit_id && can('visit.create')) {
          actions.append(button('Register visit', async () => {
            await client.request('/api/v1/visits', { method: 'POST', body: {
              horse_id: task.horse_id, reception_task_id: task.id,
            } });
            await loadVisits();
          }));
        }
        return [task.source, task.customer_name, task.phone, task.summary, `${task.status} · ${task.review_label || 'unreviewed'}`, task.assigned_to_name || task.assigned_to || 'Unassigned', actions];
      }));
    } else {
      $('api-reception-count').textContent = '—'; $('api-reception-records').replaceChildren(element('p', 'This session needs reception.read to view reception requests.'));
    }
  }
  function renderScreeningQuestions() {
    const version = screeningForms.find((row) => row.id === $('screening-version').value);
    const target = $('screening-questions'); target.replaceChildren();
    if (!version) return;
    const questions = Array.isArray(version.schema?.questions) ? version.schema.questions : [];
    if (!questions.length) {
      target.append(element('p', 'This published version contains no questions in the supported question list. Ask the form owner to provide the approved question schema.'));
      return;
    }
    for (const question of questions) {
      if (!question || typeof question.id !== 'string' || !question.id.trim()) continue;
      const wrapper = element('div'); wrapper.className = 'fld';
      const label = element('label', question.label || question.question || question.id);
      if (question.required) label.append(element('span', ' *'));
      wrapper.append(label);
      const type = String(question.type || 'text').toLowerCase();
      let input;
      if (type === 'textarea') { input = element('textarea'); input.rows = 3; }
      else if (type === 'select' || type === 'yes_no' || type === 'boolean') {
        input = element('select'); input.append(new Option('Select an answer', ''));
        const choices = type === 'yes_no' || type === 'boolean' ? [{ value: 'yes', label: 'Yes' }, { value: 'no', label: 'No' }]
          : (Array.isArray(question.options) ? question.options.map((choice) => typeof choice === 'string'
            ? { value: choice, label: choice } : choice) : []);
        choices.forEach((choice) => {
          if (choice && typeof choice.value === 'string' && typeof (choice.label ?? choice.value) === 'string')
            input.add(new Option(choice.label ?? choice.value, choice.value));
        });
      } else {
        input = element('input');
        input.type = ['number', 'date'].includes(type) ? type : 'text';
      }
      input.className = 'inp'; input.id = `screening-answer-${question.id}`;
      input.dataset.answerId = question.id; label.htmlFor = input.id;
      input.required = Boolean(question.required); wrapper.append(input); target.append(wrapper);
    }
  }
  async function loadScreening() {
    if (!can('screening.read') && !can('screening.review.read')) return;
    $('screening-area').hidden = false;
    const [forms, visits, reviews] = await Promise.all([
      can('screening.read') ? client.request('/api/v1/screening/forms') : Promise.resolve({ items: [] }),
      can('screening.read') && can('visit.read') ? client.request('/api/v1/visits') : Promise.resolve({ items: [] }),
      can('screening.review.read') ? client.request('/api/v1/screening/reviews') : Promise.resolve({ items: [] }),
    ]);
    screeningForms = forms.items || [];
    screeningVisits = (visits.items || []).filter((row) => ['REGISTERED', 'ARRIVED', 'IN_PROGRESS'].includes(row.status));
    options($('screening-version'), screeningForms, (row) => `${row.name} · v${row.version}`);
    options($('screening-visit'), screeningVisits, (row) => `${row.slip_number} · ${row.horse?.name || row.horse_id} · ${row.status}`);
    renderScreeningQuestions();
    $('screening-status').textContent = !can('screening.read') ? '' : screeningForms.length
      ? `${screeningForms.length} published questionnaire version(s) available for this branch.`
      : 'No published questionnaire versions are available in this branch yet. Client-approved form content is required before staff can complete screening.';
    $('screening-submit').disabled = !can('screening.submit') || !screeningForms.length || !screeningVisits.length
      || !$('screening-questions').querySelector('[data-answer-id]');
    if (can('screening.read') && !can('visit.read')) $('screening-status').textContent += ' This session also needs visit.read to choose a visit.';
    if (can('screening.read') && !can('screening.submit')) $('screening-status').textContent += ' This session needs screening.submit to submit answers.';
    table('screening-review-records', ['Submitted', 'Visit / horse', 'Questionnaire', 'Answers', 'Status'], (reviews.items || []).map((row) => [
      row.submitted_at, `${row.slip_number} · ${row.horse_name}`, `${row.form_name} v${row.form_version} / rev ${row.revision}`,
      element('pre', JSON.stringify(row.answers, null, 2)), row.decision,
    ]));
  }
  async function loadClinicalDrafts() {
    if (!can('visit.read') || !can('clinical_note.draft.write')) return;
    $('clinical-draft-area').hidden = false;
    const result = await client.request('/api/v1/visits');
    clinicalVisits = (result.items || []).filter((row) => ['REGISTERED', 'ARRIVED', 'IN_PROGRESS'].includes(row.status));
    options($('clinical-draft-visit'), clinicalVisits,
      (row) => `${row.slip_number} · ${row.horse?.name || row.horse_id} · ${row.status}`);
    selectClinicalDraftVisit();
    $('clinical-draft-status').textContent = clinicalVisits.length
      ? 'Draft notes are available for active Clinical visits in this branch.'
      : 'No active Clinical API visits are available in this branch.';
  }
  function selectClinicalDraftVisit() {
    const selectedId = $('clinical-draft-visit').value;
    const visit = clinicalVisits.find((row) => row.id === selectedId);
    currentClinicalNote = visit?.draft_note || null;
    $('clinical-draft-body').value = currentClinicalNote?.body || '';
    $('clinical-draft-version').value = currentClinicalNote
      ? `${currentClinicalNote.status} · revision ${currentClinicalNote.version}` : 'No draft note';
  }
  window.p1PageChanged = (page) => {
    if (!session) return;
    if (page === 'dashboard' && can('branch.read')) run(loadBranch);
    if (page === 'planned' && (can('appointment.read') || can('appointment.request') || can('roster.read') || can('roster.manage'))) run(loadSchedule);
    if (page === 'leads') { showLeadStep(activeLeadStep); run(loadLeadManagement); }
    if (page === 'history' && can('audit.read')) run(() => loadAudit());
    if (page === 'pharmacy') run(loadP1Pharmacy);
    if (page === 'waiting') run(loadVisits);
    if (page === 'inpatient') run(loadInpatientPriority);
    if (page === 'exam' && (can('screening.read') || can('screening.review.read'))) run(loadScreening);
    if (page === 'exam' && can('clinical_note.draft.write') && can('visit.read')) run(loadClinicalDrafts);
  };
  if (window.moritonUatAuth) {
    document.addEventListener('click', (event) => {
      const item = event.target.closest('[data-page]');
      if (!item) return;
      const page = item.dataset.page;
      const node = $(`page-${page}`);
      if (!node || node.hidden || item.hidden) { event.stopImmediatePropagation(); event.preventDefault(); return; }
    }, true);
  }
  document.querySelectorAll('#sb .sb-section:not(.p1-nav-group),#drawer .sb-section:not(.p1-nav-group)').forEach((heading) => {
    heading.setAttribute('role', 'button'); heading.tabIndex = 0;
    const toggle = () => { const list = heading.nextElementSibling; if (list?.classList.contains('sb-list')) list.hidden = !list.hidden; };
    heading.addEventListener('click', toggle);
    heading.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); toggle(); } });
  });
  function form(id, handler) { $(id).addEventListener('submit', (event) => { event.preventDefault(); run(async () => { const submit = $(id).querySelector('button'); const priorFeedback = feedbackRevision; submit.disabled = true; try { await handler(values($(id))); if (feedbackRevision === priorFeedback) message('Changes saved successfully.'); } finally { submit.disabled = false; } }); }); }
  async function connectSession() {
    clearSession();
    const uatAuth = window.moritonUatAuth;
    if (uatAuth) {
      client = createUatClient(() => uatAuth.getAccessToken());
      session = await client.request('/api/v1/session');
      if (session.local_prototype) throw new Error('Local prototype sessions are not permitted in shared UAT.');
    } else {
      client = createClient($('p1-api-base').value.trim());
      const csrf = await client.request('/api/v1/dev/csrf'); client.setCsrf(csrf.csrf_token);
      await client.request('/api/v1/dev/session', { method: 'POST', body: {} });
      session = await client.request('/api/v1/session');
      if (!session.local_prototype) throw new Error('This workbench requires an opted-in local development session.');
    }
    window.p1ClinicalApi = {
      get connected() { return Boolean(client && session); },
      can,
      request(path, options) { if (!client || !session) throw new Error('Connect the P1 Clinical API session first.'); return client.request(path, options); },
      searchContacts(query) { return client.request('/api/v1/contacts?q=' + encodeURIComponent(query)); },
      registerIntake(payload) { return client.request('/api/v1/registration-intakes', { method: 'POST', body: payload }); },
      listHorses() { return client.request('/api/v1/horses?limit=100'); },
    };
    $('p1-identity').textContent = `${uatAuth ? 'UAT identity' : 'Local actor'} ${session.actor_id} · branch ${session.branch_id} · expires ${session.expires_at}`;
    $('p1-api-state').textContent = 'Connected · server permissions';
    $('p1-logout').disabled = false; $('p1-connect').disabled = true; configureMenus();
    if (uatAuth && typeof window.nav === 'function') {
      const landingPage = can('lead.read') || can('lead.create') || can('reception.read') ? 'leads'
        : can('visit.read') ? 'waiting'
          : can('registry.read') || can('registry.create') ? 'register' : 'dashboard';
      window.nav(landingPage);
    }
    await loadBranch(); window.p1OriginalRegistrationReady?.();
    if (can('appointment.read') || can('appointment.request') || can('roster.read') || can('roster.manage')) await loadSchedule();
    if (can('lead.read') || can('lead.create') || can('lead.update') || can('lead.assign') || can('lead.activity.create') || can('reception.read') || can('reception.create') || can('intake.operator.create') || can('call24.intake.create')) await loadLeadManagement();
    if (can('visit.read')) await loadVisits();
    if (can('clinical_note.draft.write') && can('visit.read')) await loadClinicalDrafts();
    if (can('inpatient.read')) await loadInpatientPriority();
    if (document.querySelector('.page.active')?.id === 'page-pharmacy') await loadP1Pharmacy();
    if (uatAuth) {
      loadUserProfile().catch((error) => { $('profile-status').textContent = error.message; });
    }
  }
  document.querySelectorAll('[data-lead-step-button]').forEach((tab) => tab.addEventListener('click', () => showLeadStep(tab.dataset.leadStepButton)));
  const profileDialog = $('profile-dialog');
  async function loadUserProfile() {
    const profile = await window.moritonUatAuth.getProfile();
    const attrs = Object.fromEntries((profile.UserAttributes || []).map(({ Name, Value }) => [Name, Value]));
    const form = $('profile-details-form');
    for (const key of ['given_name', 'middle_name', 'family_name', 'phone_number']) form.elements[key].value = attrs[key] || '';
    $('profile-user-name').textContent = [attrs.given_name, attrs.middle_name, attrs.family_name].filter(Boolean).join(' ') || profile.Username || 'User profile';
  }
  async function runProfile(action) {
    try { return await action(); }
    catch (error) { $('profile-status').textContent = error.message || 'The profile request could not be completed.'; }
  }
  $('profile-menu-toggle').addEventListener('click', () => {
    const popover = $('profile-popover'); popover.hidden = !popover.hidden;
    $('profile-menu-toggle').setAttribute('aria-expanded', String(!popover.hidden));
  });
  $('profile-open').addEventListener('click', () => {
    $('profile-popover').hidden = true;
    if (window.moritonUatAuth) { profileDialog.showModal(); runProfile(loadUserProfile); }
    else message('Profile editing is available after signing in with the approved account.');
  });
  $('profile-logout').addEventListener('click', () => {
    if (window.moritonUatAuth) run(async () => { clearSession(); await window.moritonUatAuth.signOut(); });
    else if (typeof window.logout === 'function') window.logout();
  });
  $('profile-details-form').addEventListener('submit', (event) => {
    event.preventDefault(); runProfile(async () => {
      const data = values($('profile-details-form'));
      const result = await window.moritonUatAuth.updateProfile(data);
      const needsPhoneVerification = (result.CodeDeliveryDetailsList || []).some((item) => item.AttributeName === 'phone_number');
      $('profile-status').textContent = needsPhoneVerification
        ? 'Profile details saved. Enter the code sent to verify the updated phone number.'
        : 'Profile details saved.';
      $('profile-verify-form').hidden = !needsPhoneVerification;
      await loadUserProfile();
    });
  });
  $('profile-verify-form').addEventListener('submit', (event) => {
    event.preventDefault(); runProfile(async () => {
      await window.moritonUatAuth.verifyPhone(values($('profile-verify-form')).code);
      $('profile-status').textContent = 'Phone number verified.';
      $('profile-verify-form').hidden = true;
    });
  });
  $('profile-password-form').addEventListener('submit', (event) => {
    event.preventDefault(); runProfile(async () => {
      const { previous_password, proposed_password } = values($('profile-password-form'));
      await window.moritonUatAuth.changePassword(previous_password, proposed_password);
      $('profile-password-form').reset(); $('profile-status').textContent = 'Password updated.';
    });
  });
  $('p1-connect').addEventListener('click', () => run(connectSession));
  window.addEventListener('moriton-uat-authenticated', () => run(connectSession));
  $('p1-logout').addEventListener('click', () => run(async () => {
    if (window.moritonUatAuth) { clearSession(); await window.moritonUatAuth.signOut(); }
    else await window.p1Disconnect();
    message('Signed out.');
  }));
  form('branch-form', async (body) => {
    const result = await client.request('/api/v1/branches/current', { method: profile ? 'PATCH' : 'POST',
      body: { ...body, ...(profile ? { expected_version: profile.version } : {}) } });
    profile = result; await loadBranch(); $('branch-status').textContent = 'Current-branch profile saved. The intake branch list can now use this name.';
    if (can('lead.create') || can('reception.read') || can('intake.operator.create') || can('call24.intake.create')) await loadLeadManagement();
  });
  form('window-form', loadSchedule);
  $('calendar-view').addEventListener('change', () => run(async () => { setCalendarWindow($('calendar-view').value); await loadSchedule(); }));
  $('appointment-status-filter').addEventListener('change', () => run(loadSchedule));
  for (const id of ['appointment-service-filter', 'appointment-practitioner-filter', 'appointment-resource-filter']) $(id).addEventListener('change', () => run(loadSchedule));
  form('resource-form', async (body) => { await client.request('/api/v1/dev/scheduling-resources', { method: 'POST', body: { ...body, resource_type: 'room' } }); await loadSchedule(); message('Synthetic local room created.'); });
  form('appointment-form', async (body) => {
    body.service_codes = [...$('appointment-service').selectedOptions].map((option) => option.value).filter(Boolean);
    body.service_code = body.service_codes[0] || '';
    body.supporting_staff_ids = [...$('appointment-supporting-staff').selectedOptions].map((option) => option.value).filter(Boolean);
    body.starts_at = iso(body.starts_at); body.ends_at = iso(body.ends_at);
    for (const key of ['lead_id','practitioner_id','resource_id']) if (!body[key]) delete body[key];
    const fingerprint = JSON.stringify(body); let pending = null;
    try { pending = JSON.parse(sessionStorage.getItem('moriton.pending.appointment') || 'null'); } catch {}
    if (!pending || pending.fingerprint !== fingerprint) {
      pending = { fingerprint, key: crypto.randomUUID() };
      try { sessionStorage.setItem('moriton.pending.appointment', JSON.stringify(pending)); } catch {}
    }
    body.idempotency_key = pending.key;
    const result = await client.request('/api/v1/appointments', { method: 'POST', body });
    try { sessionStorage.removeItem('moriton.pending.appointment'); } catch {}
    await loadSchedule(); message('Appointment request saved once; server-side multi-service eligibility and overlap rules run again before confirmation.');
  });
  $('appointment-find-slots').addEventListener('click', () => run(async () => {
    const services = [...$('appointment-service').selectedOptions].map((option) => option.value).filter(Boolean);
    if (!services.length) throw new Error('Choose at least one configured service first.');
    const dateValue = $('appointment-form').elements.starts_at.value;
    const startDate = dateValue ? dateValue.slice(0, 10) : new Date(Date.now() + 86400000).toISOString().slice(0, 10);
    const query = new URLSearchParams({ service_code: services[0], service_codes: services.join(','), start_date: startDate, days: '7', step_minutes: '15' });
    const horse = $('appointment-form').elements.horse_id.value; if (horse) query.set('horse_id', horse);
    const appointmentForm = $('appointment-form');
    for (const [key, field] of [['lead_id', 'lead_id'], ['owner_name', 'owner_name'], ['care_setting', 'care_setting'], ['urgency', 'urgency']]) {
      const value = appointmentForm.elements[field]?.value?.trim(); if (value) query.set(key, value);
    }
    const supporting = [...$('appointment-supporting-staff').selectedOptions].map((option) => option.value).filter(Boolean);
    if (supporting.length) query.set('supporting_staff_ids', supporting.join(','));
    $('appointment-slot-status').textContent = 'Checking combined duration, clinic shifts, qualifications, resources and hard overlaps…';
    const result = await client.request('/api/v1/appointment-availability?' + query);
    const slotList = element('div'); slotList.className = 'appointment-slot-list';
    const formatSlotTime = (value) => new Intl.DateTimeFormat('en-GB', {
      timeZone: result.timezone, dateStyle: 'medium', timeStyle: 'short', hourCycle: 'h23',
    }).format(new Date(value));
    result.items.forEach((slot) => {
      const use = element('button', 'Use this slot');
      use.type = 'button'; use.className = 'appointment-slot-choice';
      use.setAttribute('aria-label', `Use appointment slot ${formatSlotTime(slot.starts_at)} to ${formatSlotTime(slot.ends_at)}`);
      use.addEventListener('click', () => run(async () => {
        $('appointment-form').elements.starts_at.value = slot.starts_at.slice(0, 16);
        $('appointment-form').elements.ends_at.value = slot.ends_at.slice(0, 16);
        const practitioner = slot.practitioners.find((row) => !row.conflict_warnings?.length) || slot.practitioners[0];
        const resource = slot.resources.find((row) => !row.conflict_warnings?.length) || slot.resources[0];
        $('appointment-practitioner').value = practitioner?.id || '';
        if (resource && $('appointment-resource').value === '') $('appointment-resource').value = resource.id;
        const warnings = (practitioner?.conflict_warnings || []).length + (resource?.conflict_warnings || []).length;
        $('appointment-slot-status').textContent = `Selected ${slot.starts_at} to ${slot.ends_at}. ${warnings ? `${warnings} conflict warning(s); booking remains allowed.` : 'No conflict warning.'} The booking is still requested until confirmed.`;
        $('appointment-slot-panel').open = false;
      }));
      const time = element('strong', `${formatSlotTime(slot.starts_at)} – ${formatSlotTime(slot.ends_at)}`);
      const vetNames = slot.practitioners.map((row) => `${row.display_name} · ${row.appointments_that_day} booking${row.appointments_that_day === 1 ? '' : 's'}${row.conflict_warnings?.length ? ' · conflict warning' : ''}`).join('; ') || 'No eligible veterinarian listed';
      const resourceNames = slot.resources.map((row) => `${row.name} · ${row.resource_type}${row.conflict_warnings?.length ? ' · conflict warning' : ''}`).join('; ') || 'No resource required';
      const details = element('span'); details.className = 'appointment-slot-choice-details';
      details.append(element('span', `Veterinarians: ${vetNames}`), element('span', `Resources: ${resourceNames}`));
      const actionLabel = element('span', 'Select slot'); actionLabel.className = 'appointment-slot-choice-action';
      use.append(time, details, actionLabel);
      slotList.append(use);
    });
    $('appointment-slot-records').replaceChildren(slotList);
    $('appointment-slot-records').classList.add('scroll');
    $('appointment-slot-status').textContent = result.items.length
      ? `${result.items.length} eligible slots found. Times are ${result.timezone}; ${result.duration_minutes}-minute bookings including configured buffers. Current hard overlaps are excluded and rechecked when you request or confirm the booking.`
      : (result.message || 'No valid slots found in this date range.');
    $('appointment-slot-toggle').textContent = `Available slots (${result.items.length})`;
    $('appointment-slot-panel').open = result.items.length > 0;
  }));
  $('call-intake-form').addEventListener('submit', (event) => {
    event.preventDefault();
    run(async () => {
    const intakeForm = $('call-intake-form');
    const normalizedPhone = normalizeMongolianPhone(intakeForm.elements.phone.value);
    intakeForm.elements.phone.setCustomValidity(normalizedPhone ? '' : 'Enter +976 followed by exactly 8 digits.');
    if (!intakeForm.reportValidity()) return;
    const body = values($('call-intake-form'));
    body.phone = normalizedPhone;
    const createLead = body.create_lead;
    delete body.create_lead;
    const intakeDetails = {};
    for (const key of ['caller_address', 'province', 'district', 'requested_service', 'horse_reference', 'microchip', 'preferred_branch_id']) {
      if (body[key].trim()) intakeDetails[key] = body[key].trim();
      delete body[key];
    }
    for (const key of ['preferred_at_local']) {
      if (body[key]) intakeDetails[key] = body[key];
      delete body[key];
    }
    const fingerprint = JSON.stringify({ body, intakeDetails });
    let pendingRetry = null;
    try { pendingRetry = JSON.parse(sessionStorage.getItem('moriton.pending.operator-intake') || 'null'); } catch {}
    if (!pendingRetry || pendingRetry.fingerprint !== fingerprint) {
      pendingRetry = { fingerprint, key: crypto.randomUUID() };
      try { sessionStorage.setItem('moriton.pending.operator-intake', JSON.stringify(pendingRetry)); } catch {}
    }
    const intake = await client.request('/api/v1/reception/tasks', { method: 'POST', body: {
      ...body, source: 'manual_operator', intake_details: intakeDetails, idempotency_key: pendingRetry.key,
    } });
    try { sessionStorage.removeItem('moriton.pending.operator-intake'); } catch {}
    $('call-intake-form').reset(); $('call-intake-validation').hidden = true;
    await loadLeadManagement();
    if (createLead === 'now' && can('lead.create')) {
      prefillLeadFromIntake({ ...intake, customer_name: body.customer_name, phone: body.phone, summary: body.summary });
    } else {
      showLeadStep('intake'); message(`Caller details saved (${intake.intake_id || intake.id}). You can create a lead later from the intake queue.`);
    }
    });
  });
  form('lead-form', async (body) => {
    if (!body.reception_task_id) delete body.reception_task_id;
    if (!body.horse_id) delete body.horse_id;
    const normalizedPhone = normalizeMongolianPhone(body.phone);
    if (!normalizedPhone) throw new Error('Enter a Mongolian phone number: +976 followed by exactly 8 digits.');
    body.phone = normalizedPhone;
    await client.request('/api/v1/leads', { method: 'POST', body });
    $('lead-form').reset(); await loadLeadManagement(); message('Lead created. It remains separate from any appointment until staff links one.');
  });
  form('lead-activity-form', async (body) => {
    const leadId = body.lead_id; delete body.lead_id;
    if (body.next_contact_at) body.next_contact_at = iso(body.next_contact_at); else delete body.next_contact_at;
    const result = await client.request(`/api/v1/leads/${leadId}/activities`, { method: 'POST', body });
    const lead = leadRows.find((row) => row.id === leadId); if (lead) await showLeadTimeline(lead);
    $('lead-activity-form').reset(); message(`Contact attempt recorded at ${result.occurred_at}.`);
  });
  form('lead-intake-link-form', async (body) => {
    const leadId = body.lead_id; delete body.lead_id;
    await client.request(`/api/v1/leads/${leadId}/intakes`, { method: 'POST', body });
    await loadLeadManagement(); message('Reception intake linked to the lead.');
  });
  $('lead-search').addEventListener('input', () => { if (can('lead.read')) run(loadLeadManagement); });
  $('lead-status-filter').addEventListener('change', () => { if (can('lead.read')) run(loadLeadManagement); });
  $('lead-overdue-filter').addEventListener('change', () => { if (can('lead.read')) run(loadLeadManagement); });
  for (const id of ['intake-search', 'intake-assignee-filter', 'intake-after-filter', 'intake-before-filter'])
    $(id).addEventListener('change', () => { if (can('reception.read')) run(loadLeadManagement); });
  for (const id of ['intake-status-filter', 'intake-overdue-filter'])
    $(id).addEventListener('change', () => { if (can('reception.read')) run(loadLeadManagement); });
  $('reception-intake-refresh').addEventListener('click', () => run(loadLeadManagement));
  $('lead-queue-refresh').addEventListener('click', () => run(loadLeadManagement));
  $('lead-timeline-load').addEventListener('click', () => run(async () => {
    const lead = leadRows.find((row) => row.id === $('lead-timeline-lead').value);
    if (!lead) throw new Error('Select a lead before loading its timeline.');
    await showLeadTimeline(lead);
  }));
  form('roster-practitioner-form', async (body) => { await client.request('/api/v1/roster/practitioners', { method: 'POST', body }); await loadSchedule(); message('Practitioner added to the local roster.'); });
  form('roster-qualification-form', async (body) => {
    const practitioner = body.practitioner_id; delete body.practitioner_id;
    body.kind = 'qualification'; body.valid_from = iso(body.valid_from);
    if (body.valid_until) body.valid_until = iso(body.valid_until); else delete body.valid_until;
    await client.request(`/api/v1/roster/practitioners/${practitioner}/entries`, { method: 'POST', body });
    await loadSchedule(); message('Qualification recorded. Configured service rules use it when calculating eligible slots.');
  });
  form('roster-shift-form', async (body) => {
    const practitioner = body.practitioner_id; delete body.practitioner_id;
    body.kind = 'shift'; body.starts_at = iso(body.starts_at); body.ends_at = iso(body.ends_at);
    const result = await client.request(`/api/v1/roster/practitioners/${practitioner}/entries`, { method: 'POST', body });
    await loadSchedule();
    message(result.impacted_appointments?.length
      ? `Roster entry recorded. Review ${result.impacted_appointments.length} overlapping appointment(s) for ${result.impacted_appointments.map((item) => item.reference_number).join(', ')}.`
      : 'Roster entry recorded and audited.');
  });
  form('schedule-resource-form', async (body) => {
    await client.request('/api/v1/roster/resources', { method: 'POST', body });
    $('schedule-resource-form').reset(); await loadSchedule(); message('Scheduling resource added and audited.');
  });
  form('appointment-service-form', async (body) => {
    body.kind = 'service'; body.duration_minutes = Number(body.duration_minutes);
    body.preparation_minutes = Number(body.preparation_minutes || 0); body.recovery_minutes = Number(body.recovery_minutes || 0);
    body.qualification_codes = body.qualification_codes.split(',').map((item) => item.trim()).filter(Boolean);
    body.assignment_approval_required = Boolean(body.assignment_approval_required);
    await client.request('/api/v1/appointment-configuration', { method: 'POST', body });
    $('appointment-service-form').reset(); await loadSchedule(); message('Service booking rules added to this branch.');
  });
  form('branch-hours-form', async (body) => {
    body.kind = 'working_hours'; body.weekday = Number(body.weekday); body.closed = Boolean(body.closed);
    await client.request('/api/v1/appointment-configuration', { method: 'POST', body });
    $('branch-hours-form').reset(); await loadSchedule(); message('Branch working hours added and audited.');
  });
  form('audit-form', () => loadAudit()); $('audit-next').addEventListener('click', () => run(() => loadAudit(true)));
  $('p1-prescription-form').addEventListener('submit', (event) => {
    event.preventDefault();
    run(async () => {
      if (!can('pharmacy.prescribe') || !can('visit.read')) throw new Error('The server session needs pharmacy.prescribe and visit.read.');
      const body = values($('p1-prescription-form'));
      const visitId = body.visit_id; delete body.visit_id;
      await client.request(`/api/v1/visits/${visitId}/prescriptions`, { method: 'POST', body });
      $('p1-prescription-form').reset();
      await loadP1Pharmacy();
      $('p1-pharmacy-status').textContent = 'Prescription draft saved. No stock was reserved or posted to Odoo.';
    });
  });
  $('screening-version').addEventListener('change', renderScreeningQuestions);
  $('clinical-draft-visit').addEventListener('change', selectClinicalDraftVisit);
  $('clinical-draft-form').addEventListener('submit', (event) => {
    event.preventDefault(); run(async () => {
      const form = $('clinical-draft-form');
      if (!form.reportValidity()) return;
      const visitId = $('clinical-draft-visit').value;
      if (!visitId) throw new Error('Select a Clinical visit first.');
      const submit = $('clinical-draft-save'); submit.disabled = true;
      try {
        const body = $('clinical-draft-body').value.trim();
        if (currentClinicalNote) {
          await client.request(`/api/v1/clinical-notes/${currentClinicalNote.id}/revisions`, {
            method: 'POST', body: { expected_version: currentClinicalNote.version, body },
          });
        } else {
          await client.request(`/api/v1/visits/${visitId}/draft-notes`, {
            method: 'POST', body: { note_type: 'general', body },
          });
        }
        await loadClinicalDrafts();
        $('clinical-draft-status').textContent = 'Unsigned draft saved with version history and audit record.';
      } finally { submit.disabled = false; }
    });
  });
  $('screening-form').addEventListener('submit', (event) => {
    event.preventDefault(); run(async () => {
      const form = $('screening-form');
      if (!form.reportValidity()) return;
      const answers = {};
      for (const field of $('screening-questions').querySelectorAll('[data-answer-id]'))
        answers[field.dataset.answerId] = field.value;
      const submit = $('screening-submit'); submit.disabled = true;
      try {
        const result = await client.request('/api/v1/screening/answers', { method: 'POST', body: {
          form_version_id: $('screening-version').value, visit_id: $('screening-visit').value, answers,
        } });
        $('screening-review-note').textContent = `Submitted (revision ${result.revision}). Status: ${result.review.decision}. Vet review is pending; no clinical clearance was granted.`;
        $('screening-status').textContent = 'Answers submitted and audit recorded.';
        form.reset(); $('screening-questions').replaceChildren();
      } finally { submit.disabled = false; }
    });
  });
  $('api-refresh-visits').addEventListener('click', () => run(loadVisits));
  const localValue = (date) => {
    const parts = new Intl.DateTimeFormat('en-CA', { timeZone: branchTimezone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(date);
    const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
    return `${values.year}-${values.month}-${values.day}T${values.hour}:${values.minute}`;
  };
  const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1); tomorrow.setHours(9, 0, 0, 0);
  $('window-start').value = localValue(new Date(tomorrow.getTime() - 3600000)); $('window-end').value = localValue(new Date(tomorrow.getTime() + 86400000));
  for (const input of $('appointment-form').querySelectorAll('input[type="datetime-local"]')) input.value = localValue(new Date(tomorrow.getTime() + (input.name === 'ends_at' ? 3600000 : 0)));
}
