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
  ['leads', 'Lead management', ['lead.read', 'lead.create', 'lead.update', 'lead.assign', 'lead.activity.create', 'reception.read', 'reception.create', 'call24.intake.create'], '📞'],
  ['appointments', 'Appointments and roster', ['appointment.read', 'roster.read'], '🗓️'],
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
  const placements = { branch: 'page-dashboard', leads: 'page-leads', appointments: 'page-planned', audit: 'page-history' };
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
  let client, session, profile = null, cursor = null, screeningForms = [], screeningVisits = [];
  let clinicalVisits = [], currentClinicalNote = null;
  const can = (permission) => session?.permissions.includes(permission);
  const element = (tag, text) => { const node = document.createElement(tag); if (text !== undefined) node.textContent = String(text); return node; };
  function message(text, error = false) { $('p1-status').textContent = text; $('p1-status').className = error ? 'error' : 'ok'; }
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
      const active = document.querySelector('.page.active')?.id;
      const target = active === 'page-dashboard' ? $('branch-status')
        : active === 'page-waiting' ? $('api-waiting-status')
        : active === 'page-planned' ? $('schedule-status')
        : active === 'page-history' ? $('audit-status')
          : active === 'page-exam' && !$('screening-area').hidden ? $('screening-status')
            : active === 'page-pharmacy' && !$('p1-pharmacy-area').hidden ? $('p1-pharmacy-status') : $('p1-status');
      target.textContent = error.message; target.className = 'p1-api-status error';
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
  function iso(value) { const date = new Date(value); if (!value || !Number.isFinite(date.getTime())) throw new Error('Enter a valid date and time.'); return date.toISOString(); }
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
    b.addEventListener('click', () => run(async () => { b.disabled = true; try { await action(); } finally { b.disabled = false; } }));
    return b;
  }
  function options(select, rows, label) {
    const prior = select.value; select.replaceChildren(new Option('Select a record', ''));
    rows.forEach((row) => select.add(new Option(label(row), row.id)));
    if (rows.some((row) => row.id === prior)) select.value = prior;
  }
  function configureMenus() {
    for (const id of ['p1-nav-heading', 'p1-nav-list', 'p1-drawer-heading', 'p1-drawer-list', 'p1-mobile-nav']) $(id).hidden = true;
    $('branch').hidden = !can('branch.read') && !can('branch.manage');
    const canLeads = can('lead.read') || can('lead.create') || can('lead.update') || can('lead.assign') || can('lead.activity.create') || can('reception.read') || can('reception.create') || can('call24.intake.create');
    $('leads').hidden = !canLeads;
    $('appointments').hidden = !can('appointment.read') && !can('appointment.request') && !can('roster.read');
    $('lead-management-area').hidden = !canLeads;
    $('call-intake-card').hidden = !can('call24.intake.create');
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
      planned: ['appointment.read', 'appointment.request', 'roster.read'],
      leads: ['lead.read', 'lead.create', 'lead.update', 'lead.assign', 'lead.activity.create', 'reception.read', 'reception.create', 'call24.intake.create'],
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
        planned: ['appointment.read', 'appointment.request', 'roster.read'],
        pharmacy: ['pharmacy.read', 'pharmacy.prescribe'], leads: ['lead.read', 'lead.create', 'lead.update', 'lead.activity.create', 'reception.read', 'reception.create', 'call24.intake.create'],
        history: ['audit.read'],
      };
      for (const [page, permissions] of Object.entries(uatPageRules)) {
        const allowed = permissions.some((permission) => can(permission));
        const pageNode = $(`page-${page}`);
        if (pageNode) pageNode.hidden = !allowed;
        for (const item of document.querySelectorAll(`[data-page="${page}"]`)) item.hidden = !allowed;
      }
      for (const page of ['inpatient', 'timesheet', 'lab', 'review', 'finance', 'kpi', 'report', 'admin']) {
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
    for (const item of document.querySelectorAll('[data-page="leads"]')) item.hidden = !canLeads;
    for (const [id, permission] of [['branch-form', 'branch.manage'],
      ['resource-form', 'demo.resource.create'], ['appointment-form', 'appointment.request'],
      ['roster-admin-area', 'roster.manage'], ['lead-form', 'lead.create'],
      ['lead-activity-form', 'lead.activity.create'], ['lead-intake-link-form', 'lead.update']]) $(id).hidden = !can(permission);
    $('lead-activity-form').hidden = !can('lead.activity.create') || !can('lead.read');
    $('lead-intake-link-form').hidden = !can('lead.update') || !can('lead.read') || !can('reception.read');
    const leadStepAccess = {
      intake: can('call24.intake.create') || can('reception.read'),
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
  }
  async function loadBranch() {
    if (!can('branch.read')) return;
    const result = await client.request('/api/v1/branches/current'); profile = result.profile;
    $('branch-record').textContent = profile ? `${profile.display_name} (${profile.code}) · version ${profile.version}` : `Branch ${result.branch_id}: profile not yet recorded.`;
    $('branch-status').textContent = profile ? 'Branch profile is saved.' : 'Save this current-branch profile with branch.manage to make it available in the required intake branch list. This does not create a new operational branch.';
    if (profile) { $('branch-form').elements.display_name.value = profile.display_name; $('branch-form').elements.code.value = profile.code; }
  }
  function windowQuery() { return new URLSearchParams({ starts_at: iso($('window-start').value), ends_at: iso($('window-end').value) }); }
  async function loadSchedule() {
    const query = windowQuery();
    let horseNames = new Map();
    if (can('registry.read')) {
      const horses = await client.request('/api/v1/horses?limit=100');
      horseNames = new Map(horses.items.map((row) => [row.id, row.name]));
      for (const select of document.querySelectorAll('[data-horses]')) options(select, horses.items, (row) => row.name);
    }
    if (can('roster.read')) {
      const roster = await client.request('/api/v1/roster?' + query);
      options($('appointment-resource'), roster.resources.filter((row) => row.active), (row) => row.name);
      options($('roster-qual-practitioner'), roster.practitioners.filter((row) => row.active), (row) => row.display_name);
      options($('roster-shift-practitioner'), roster.practitioners.filter((row) => row.active), (row) => row.display_name);
      const names = new Map(roster.practitioners.map((row) => [row.id, row.display_name]));
      table('roster-records', ['Practitioner', 'Recorded qualifications', 'Shifts in window'], roster.practitioners.map((row) => [names.get(row.id),
        roster.qualifications.filter((q) => q.practitioner_id === row.id).map((q) => `${q.code} (${q.valid_from} – ${q.valid_until || 'open'})`).join('; '),
        roster.shifts.filter((s) => s.practitioner_id === row.id).map((s) => `${s.status}: ${s.starts_at} – ${s.ends_at}`).join('; ')]));
    }
    if (can('appointment.read')) {
      const result = await client.request('/api/v1/appointments?' + query);
      table('appointment-records', ['Horse', 'Window', 'Status/version', 'Actions'], result.items.map((row) => {
        const actions = element('div'); actions.className = 'actions';
        const mutate = (action) => async () => {
          const body = { action, expected_version: row.version };
          if (['cancel', 'reschedule'].includes(action)) { body.reason = $('change-reason').value.trim(); if (!body.reason) throw new Error('Enter a reason for this change.'); }
          if (action === 'reschedule') { body.starts_at = iso($('new-start').value); body.ends_at = iso($('new-end').value); }
          await client.request(`/api/v1/appointments/${row.id}/actions`, { method: 'POST', body });
          await loadSchedule(); message(`Appointment ${action} saved with audit history.`);
        };
        if (row.status === 'REQUESTED' && can('appointment.confirm')) actions.append(button('Confirm', mutate('confirm')));
        if (row.status === 'CONFIRMED' && can('appointment.arrive')) actions.append(button('Record arrival', mutate('arrive')));
        if (['REQUESTED', 'CONFIRMED'].includes(row.status)) for (const [action, label] of [['reschedule', 'Reschedule'], ['cancel', 'Cancel']]) if (can('appointment.' + action)) actions.append(button(label, mutate(action)));
        return [horseNames.get(row.horse_id) || row.horse_id, `${row.starts_at} – ${row.ends_at}`, `${row.status} / ${row.version}`, actions];
      }));
    }
    if (can('lead.read') || can('lead.create') || can('lead.update') || can('lead.activity.create')) await loadLeadManagement();
  }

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
    table('lead-timeline', ['Time', 'Activity', 'Contact', 'Outcome / status', 'Notes', 'Next action'], result.items.map((row) => [
      row.occurred_at, row.kind, row.channel || '—', row.outcome || [row.from_status, row.to_status].filter(Boolean).join(' → ') || '—',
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
    if (!can('lead.read') && !can('lead.create') && !can('lead.update') && !can('lead.assign') && !can('lead.activity.create') && !can('reception.read') && !can('reception.create') && !can('call24.intake.create')) return;
    if (can('reception.read')) {
      const tasks = await client.request('/api/v1/reception/tasks');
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
          row.intake_details?.preferred_at_local].filter(Boolean).join(' · ') || '—',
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
        ? 'Assignment candidates are active branch members with lead.read access; actor IDs are shown because no staff directory names are available in this API.'
        : 'Lead assignment is hidden unless the server grants lead.assign.';
      const selectedStatus = $('lead-status-filter').value;
      $('lead-status-filter').replaceChildren(new Option('All statuses', ''));
      (result.status_choices || []).forEach((choice) => $('lead-status-filter').add(new Option(choice.label, choice.value)));
      $('lead-status-filter').value = selectedStatus;
      $('lead-status').textContent = 'Showing branch-scoped leads.';
      table('lead-records', ['Lead ID / contact', 'Horse', 'Source', 'Status', 'Assigned actor ID', 'Service / request', 'Contact / next follow-up', 'Intakes / appointments', 'Actions'], leadRows.map((row) => {
        const actions = element('div'); actions.className = 'actions';
        if (can('lead.update') && leadEditableChoices.some((choice) => choice.value === row.status)) {
          const select = element('select'); select.className = 'inp';
          leadEditableChoices.forEach((choice) => select.add(new Option(choice.label, choice.value)));
          select.value = row.status;
          actions.append(select, button('Save status', async () => {
            const body = { status: select.value, expected_version: row.version };
            if (select.value === 'CLOSED') {
              body.closure_reason = window.prompt('Reason for closing this lead?')?.trim() || '';
              if (!body.closure_reason) throw new Error('A closure reason is required.');
            }
            await client.request(`/api/v1/leads/${row.id}`, { method: 'PATCH', body });
            await loadLeadManagement(); message('Lead status saved and recorded in its timeline.');
          }));
        } else if (can('lead.update')) actions.append(element('span', 'Status follows appointment/visit workflow or approved closure rules.'));
        if (can('lead.assign')) {
          const select = element('select'); select.className = 'inp';
          select.add(new Option('Select assignee', ''));
          leadAssignees.forEach((person) => select.add(new Option(`${person.actor_id} · ${(person.roles || []).join(', ')}`, person.actor_id)));
          if (row.assigned_to && leadAssignees.some((person) => person.actor_id === row.assigned_to)) select.value = row.assigned_to;
          actions.append(select, button('Assign', async () => {
            if (!select.value) throw new Error('Choose an active branch member with lead.read access.');
            await client.request(`/api/v1/leads/${row.id}`, { method: 'PATCH', body: { assigned_to: select.value, expected_version: row.version } });
            await loadLeadManagement(); message('Lead assignment saved and recorded in the audit history.');
          }));
        }
        actions.append(button('View timeline', () => showLeadTimeline(row)));
        return [`${row.id} · ${row.contact_name || 'Unnamed contact'} · ${row.phone || 'No phone'}`, row.horse_id || 'Unlinked', displayIntakeSource(row.source),
          leadStatusLabels[row.status] || row.status, row.assigned_to || 'Unassigned',
          [row.request_type, row.requested_service, row.summary].filter(Boolean).join(' · ') || '—',
          `${row.last_contact_at || 'No contact recorded'} · ${row.overdue_follow_up ? 'OVERDUE: ' : ''}${row.next_contact_at || 'No follow-up date'}`,
          `${row.intake_count} intakes · ${row.appointment_count} appointments · ${row.contact_attempt_count} contacts`, actions];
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
      table('api-reception-records', ['Source', 'Caller', 'Phone', 'Request', 'Status', 'Actions'], inbox.items.map((task) => {
        const actions = element('div'); actions.className = 'actions';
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
        return [task.source, task.customer_name, task.phone, task.summary, task.status, actions];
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
    if (page === 'planned' && (can('appointment.read') || can('appointment.request') || can('roster.read'))) run(loadSchedule);
    if (page === 'leads') { showLeadStep(activeLeadStep); run(loadLeadManagement); }
    if (page === 'history' && can('audit.read')) run(() => loadAudit());
    if (page === 'pharmacy') run(loadP1Pharmacy);
    if (page === 'waiting') run(loadVisits);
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
  function form(id, handler) { $(id).addEventListener('submit', (event) => { event.preventDefault(); run(async () => { const submit = $(id).querySelector('button'); submit.disabled = true; try { await handler(values($(id))); } finally { submit.disabled = false; } }); }); }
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
    await loadBranch(); window.p1OriginalRegistrationReady?.();
    if (can('appointment.read') || can('appointment.request') || can('roster.read')) await loadSchedule();
    if (can('lead.read') || can('lead.create') || can('lead.update') || can('lead.assign') || can('lead.activity.create') || can('reception.read') || can('reception.create') || can('call24.intake.create')) await loadLeadManagement();
    if (can('visit.read')) await loadVisits();
    if (can('clinical_note.draft.write') && can('visit.read')) await loadClinicalDrafts();
    if (document.querySelector('.page.active')?.id === 'page-pharmacy') await loadP1Pharmacy();
    if (uatAuth) {
      if (typeof window.nav === 'function') window.nav(can('lead.read') || can('lead.create') || can('reception.read') ? 'leads' : can('visit.read') ? 'waiting' : can('registry.read') || can('registry.create') ? 'register' : 'dashboard');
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
    if (can('lead.create') || can('reception.read') || can('call24.intake.create')) await loadLeadManagement();
  });
  form('window-form', loadSchedule);
  form('resource-form', async (body) => { await client.request('/api/v1/dev/scheduling-resources', { method: 'POST', body: { ...body, resource_type: 'room' } }); await loadSchedule(); message('Synthetic local room created.'); });
  form('appointment-form', async (body) => { body.starts_at = iso(body.starts_at); body.ends_at = iso(body.ends_at); if (!body.lead_id) delete body.lead_id; await client.request('/api/v1/appointments', { method: 'POST', body }); await loadSchedule(); message('Appointment requested; it remains unconfirmed and creates no visit or clinical clearance.'); });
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
    for (const key of ['caller_address', 'province', 'district', 'requested_service', 'horse_reference', 'preferred_branch_id']) {
      if (body[key].trim()) intakeDetails[key] = body[key].trim();
      delete body[key];
    }
    for (const key of ['preferred_at_local']) {
      if (body[key]) intakeDetails[key] = body[key];
      delete body[key];
    }
    const intake = await client.request('/api/v1/reception/tasks', { method: 'POST', body: { ...body, source: 'call24_operator', intake_details: intakeDetails } });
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
    if (!body.next_contact_at) delete body.next_contact_at;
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
    await loadSchedule(); message('Qualification recorded. Eligibility rules are not yet enforced.');
  });
  form('roster-shift-form', async (body) => {
    const practitioner = body.practitioner_id; delete body.practitioner_id;
    body.kind = 'shift'; body.starts_at = iso(body.starts_at); body.ends_at = iso(body.ends_at);
    await client.request(`/api/v1/roster/practitioners/${practitioner}/entries`, { method: 'POST', body });
    await loadSchedule(); message('Duty shift recorded.');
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
  const localValue = (date) => new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1); tomorrow.setHours(9, 0, 0, 0);
  $('window-start').value = localValue(new Date(tomorrow.getTime() - 3600000)); $('window-end').value = localValue(new Date(tomorrow.getTime() + 86400000));
  for (const input of $('appointment-form').querySelectorAll('input[type="datetime-local"]')) input.value = localValue(new Date(tomorrow.getTime() + (input.name === 'ends_at' ? 3600000 : 0)));
  $('new-start').value = localValue(new Date(tomorrow.getTime() + 7200000)); $('new-end').value = localValue(new Date(tomorrow.getTime() + 10800000));
}
