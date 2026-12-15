// Run from the project root: node tests/patient_lookup_dom.js
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
class Element {
  constructor(tag = 'div') {
    this.tagName = tag; this.children = []; this.handlers = {}; this.value = '';
    this.textContent = ''; this.disabled = false; this.hidden = false; this.dataset = {};
    this.classList = { add() {}, remove() {}, toggle() {} };
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }
  async fire(name) {
    for (const fn of this.handlers[name] || []) await fn({ target: this, preventDefault() {} });
    await new Promise(setImmediate);
  }
  setAttribute(name, value) { this[name] = value; }
  querySelectorAll(tag) {
    return this.children.flatMap(child => [...(child.tagName === tag ? [child] : []), ...child.querySelectorAll(tag)]);
  }
  contains() { return false; }
  scrollIntoView() {}
  showModal() { this.open = true; }
  close() { this.open = false; void this.fire('close'); }
}
const html = fs.readFileSync('frontend/index.html', 'utf8');
const elements = Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(m => [m[1], new Element()]));
const requests = [];
const visits = Array.from({ length: 21 }, (_, i) => ({ visit_date: `day ${i + 1}`, diagnosis_code: 'D1', note: '<script>test</script>' }));
function patient(id, offset = 0, limit = 20) {
  return { hospital_id: '2', local_patient_id: id, offset, visit_total: visits.length,
    details: id === 'review' ? null : { first_name: '<img src=x onerror=alert(1)>', phone: '+61477855754' },
    details_status: id === 'review' ? 'awaiting_review' : 'confirmed', visits: visits.slice(offset, offset + limit) };
}
function response(data, status = 200) { return { ok: status < 400, status, json: async () => data }; }
let releaseOld;
let incoming = [];
let outgoing = [];
let receivedHistory = [];
let latestRequest = null;
let previewScope = {fields:['first_name'],clinical_fields:['diagnosis']};
const context = vm.createContext({
  document: { getElementById: id => { assert.ok(elements[id], `Missing element ${id}`); return elements[id]; },
    createElement: tag => new Element(tag), querySelector() { return null; } },
  window: { addEventListener() {} }, sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  URL, AbortSignal, setInterval() {}, setTimeout, console,
  fetch: async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : null;
    requests.push({ url, method: options.method || 'GET', body });
    if (url === '/api/health') return response({ status: 'ok' });
    if (url.startsWith('/api/information-requests?')) {
      const params = new URL('http://local' + url).searchParams, offset = Number(params.get('incoming_offset'));
      return response({incoming: incoming.slice(offset, offset + 10), outgoing, deliveries: [], incoming_total: incoming.length, outgoing_total: outgoing.length});
    }
    if (url.startsWith('/api/information-responses?')) return response({items: receivedHistory, total: receivedHistory.length});
    if (url.startsWith('/api/information-responses/')) return response({id:'history-id', request_id:'sent-request', peer_site:'1', local_patient_id:'038', direction:'received',status:'received',payload:{details:{first_name:'Received snapshot'},visits:[{diagnosis_code:'D1'}],note:'Delivered'}});
    if (url === '/api/information-requests/links') {
      if (body.patient_id === 'broker-offline') return response({detail: 'Broker unavailable'}, 503);
      return response({status: body.patient_id === 'no-links' ? 'no_linked_hospitals'
        : body.patient_id === 'not-submitted' ? 'not_submitted' : body.patient_id === 'pending' ? 'awaiting_linkage' : 'linked',
        linked_hospitals: ['1','3'], latest_request: body.patient_id === '038' ? latestRequest : null});
    }
    if (url === '/api/information-requests') {
      latestRequest = {id:'request-id', created_at:'2026-12-08T01:00:00Z', requested_details: body.requested_details, recipients:[{site_id:'1',status:'waiting'},{site_id:'3',status:'waiting'}]};
      return response({id: 'request-id'});
    }
    if (url === '/api/information-requests/sent-request') return response({created_at: '2026-12-08T01:00:00Z', recipients: [
      {site_id: '2', status: 'received', response: {prepared_at: '2026-12-08T02:00:00Z', details: {first_name: 'Snapshot name'},
        visits: [{diagnosis_code: 'D1'}], note: '<script>plain text</script>'}}]});
    if (url.includes('/preview?')) return response({details: !previewScope || previewScope.fields.includes('first_name') ? {first_name: 'Private name'} : {}, revision: 'a'.repeat(64),
      requested_details: previewScope,
      visits: [{id: 'visit-1', fields: {diagnosis_code: 'D1'}}], visit_total: 1, offset: 0});
    if (url.endsWith('/selected-response')) return response({status: 'pending'});
    if (url.endsWith('/decline')) { incoming = []; return response({status: 'declined'}); }
    assert.equal(url, '/api/patients/lookup');
    assert.equal(options.method, 'POST');
    assert.deepEqual(Object.keys(body).sort(), ['limit', 'offset', 'patient_id']);
    if (body.patient_id === 'old') return new Promise(resolve => { releaseOld = () => resolve(response(patient('old'))); });
    if (body.patient_id === 'missing') return response({ detail: 'Patient not found in this hospital' }, 404);
    if (body.patient_id === 'unconfigured') return response({ detail: 'Set HOSPITAL_ID to search' }, 503);
    return response(patient(body.patient_id, body.offset, body.limit));
  }
});
vm.runInContext(fs.readFileSync('frontend/app.js', 'utf8'), context);
const run = code => vm.runInContext(code, context);
const lastLookup = () => requests.filter(r => r.url === '/api/patients/lookup').at(-1);
const brokerPosts = () => requests.filter(r => r.url === '/api/information-requests' && r.method === 'POST');
(async () => {
  await new Promise(setImmediate);
  elements.informationPatient.value = '038';
  await elements.informationSearch.fire('submit');
  assert.equal(elements.localPatientResult.hidden, false);
  assert.equal(elements.localPatientTitle.textContent, 'Hospital 2 · Local patient 038');
  assert.equal(elements.localPatientDetails.querySelectorAll('dd')[0].textContent, '<img src=x onerror=alert(1)>');
  assert.equal(elements.localPatientDetails.querySelectorAll('img').length, 0, 'Patient values are text');
  assert.equal(elements.localPatientVisits.children.length, 20);
  assert.equal(brokerPosts().length, 0, 'Search must not create a broker request');
  assert.match(elements.localPatientLinkageStatus.textContent, /Hospital 1, Hospital 3/);
  assert.equal(lastLookup().body.patient_id, '038', 'Keep leading zeros');
  await elements.localPatientNext.fire('click');
  assert.equal(lastLookup().body.offset, 20);
  assert.equal(elements.localPatientVisits.children.length, 1);
  assert.equal(elements.localPatientNext.disabled, true);
  await elements.localPatientPrevious.fire('click');
  assert.equal(lastLookup().body.offset, 0);
  await elements.localPatientRequest.fire('click');
  assert.equal(elements.informationRequestDialog.open, true);
  assert.equal(elements.informationRequestSend.disabled, true, 'Nothing is requested by default');
  await elements.informationRequestSend.fire('click');
  assert.equal(brokerPosts().length, 0, 'Opening selection must not create a request');
  await elements.informationRequestCancel.fire('click');
  assert.equal(elements.informationRequestDialog.open, false);
  assert.equal(brokerPosts().length, 0, 'Cancel does not send a request');
  await elements.localPatientRequest.fire('click');
  const requestChoice = elements.informationRequestClinical.querySelectorAll('input').find(input => input.value === 'diagnosis');
  requestChoice.checked = true; await requestChoice.fire('change');
  assert.equal(elements.informationRequestSend.disabled, false);
  await elements.informationRequestSend.fire('click');
  assert.equal(brokerPosts().length, 1);
  assert.equal(brokerPosts()[0].body.patient_id, '038');
  assert.deepEqual(brokerPosts()[0].body.requested_details, {fields: [], clinical_fields: ['diagnosis']});
  assert.equal(elements.informationRequestDialog.open, false);
  assert.ok(elements.localPatientLinkageRequests.querySelectorAll('p').some(p => /Waiting for approval/.test(p.textContent)));
  elements.informationPatient.value = 'missing'; await elements.informationPatient.fire('input');
  assert.equal(elements.localPatientResult.hidden, true);
  assert.equal(elements.localPatientDetails.children.length, 0, 'Clear personal details on a new ID');
  await elements.informationSearch.fire('submit');
  assert.match(elements.localPatientError.textContent, /not found/);
  assert.equal(elements.localPatientResult.hidden, true);
  elements.informationPatient.value = 'review'; await elements.informationSearch.fire('submit');
  assert.equal(elements.localPatientDetails.children.length, 0, 'Unconfirmed proposals are not presented as confirmed');
  assert.match(elements.localPatientDetailsStatus.textContent, /awaiting local review/);
  assert.equal(elements.localPatientVisits.children.length, 20);
  elements.informationPatient.value = 'old';
  const oldRequest = elements.informationSearch.fire('submit');
  await new Promise(setImmediate);
  elements.informationPatient.value = 'new'; await elements.informationPatient.fire('input');
  await elements.informationSearch.fire('submit');
  releaseOld(); await oldRequest;
  assert.equal(run('localPatient.local_patient_id'), 'new', 'Ignore stale lookup responses');
  elements.informationPatient.value = 'unconfigured'; await elements.informationSearch.fire('submit');
  assert.match(elements.localPatientError.textContent, /HOSPITAL_ID/);
  assert.equal(elements.localPatientResult.hidden, true);
  assert.equal(elements.localPatientSearchButton.disabled, false);
  incoming = [{ id: 'incoming-request', patient_id: '038', requester_site: '1' }];
  await elements.informationIncomingTab.fire('click');
  await elements.informationIncoming.querySelectorAll('button')[0].fire('click');
  assert.equal(elements.informationReviewDialog.open, true);
  assert.equal(elements.informationReviewSend.disabled, true, 'No information selected implicitly');
  assert.equal(elements.informationReviewContent.querySelectorAll('textarea').length, 0, 'A note was not requested');
  assert.ok(elements.informationReviewContent.querySelectorAll('p').some(p => /First name, Diagnosis/.test(p.textContent)));
  assert.equal(brokerPosts().length, 1);
  await elements.informationReviewCancel.fire('click');
  assert.equal(elements.informationReviewDialog.open, false);
  assert.equal(requests.filter(r => r.url.endsWith('/selected-response')).length, 0, 'Cancel leaves the request pending');
  await elements.informationIncoming.querySelectorAll('button')[0].fire('click');
  const checkboxes = elements.informationReviewContent.querySelectorAll('input');
  checkboxes[1].checked = true; await checkboxes[1].fire('change');
  assert.equal(elements.informationReviewSend.disabled, false);
  await elements.informationReviewSend.fire('click');
  const sent = requests.find(r => r.url.endsWith('/selected-response')).body;
  assert.equal(sent.fields.length, 0); assert.deepEqual(sent.visit_ids, ['visit-1']);
  assert.equal('patient_id' in sent, false, 'Response patient is resolved by the backend');
  previewScope = {fields:['first_name'],clinical_fields:[]};
  await elements.informationIncoming.querySelectorAll('button')[0].fire('click');
  assert.equal(elements.informationReviewContent.querySelectorAll('input').length, 1, 'Personal-only requests hide clinical visit choices');
  assert.equal(elements.informationReviewContent.querySelectorAll('textarea').length, 0);
  await elements.informationReviewCancel.fire('click');
  previewScope = {fields:[],clinical_fields:['note']};
  await elements.informationIncoming.querySelectorAll('button')[0].fire('click');
  assert.equal(elements.informationReviewContent.querySelectorAll('textarea').length, 1, 'Requested notes allow an additional response note');
  assert.ok(!elements.informationReviewContent.querySelectorAll('span').some(span => /Private name/.test(span.textContent)));
  await elements.informationReviewCancel.fire('click');
  previewScope = null;
  await elements.informationIncoming.querySelectorAll('button')[0].fire('click');
  assert.ok(elements.informationReviewContent.querySelectorAll('p').some(p => /Older request/.test(p.textContent)));
  await elements.informationReviewCancel.fire('click');
  previewScope = {fields:['first_name'],clinical_fields:['diagnosis']};
  await elements.informationIncomingTab.fire('click');
  incoming = Array.from({length:12}, (_,i) => ({id: 'request-'+i, patient_id: '038', requester_site: '1'}));
  await run('refreshInformation()');
  assert.equal(elements.informationIncoming.querySelectorAll('tr').length, 11, 'Only ten requests displayed');
  assert.match(elements.informationPage.textContent, /1–10 of 12/);
  await elements.informationNext.fire('click');
  assert.equal(elements.informationIncoming.querySelectorAll('tr').length, 3);
  await elements.informationPrevious.fire('click');
  await elements.informationIncoming.querySelectorAll('button')[1].fire('click');
  assert.equal(elements.informationReviewSend.textContent, 'Decline request');
  await elements.informationReviewCancel.fire('click');
  assert.equal(requests.filter(r => r.url.endsWith('/decline')).length, 0);
  await elements.informationIncoming.querySelectorAll('button')[1].fire('click');
  await elements.informationReviewSend.fire('click');
  assert.equal(requests.filter(r => r.url.endsWith('/decline')).length, 1);
  outgoing = [{id: 'sent-request', patient_id: '038', recipients: [{site_id: '2', status: 'received'}]}];
  await elements.informationOutgoingTab.fire('click');
  assert.equal(elements.informationIncomingPanel.hidden, true);
  await elements.informationOutgoing.querySelectorAll('button')[0].fire('click');
  assert.equal(elements.informationReviewSend.hidden, true);
  assert.ok(elements.informationReviewContent.querySelectorAll('dd').some(e => e.textContent === 'Snapshot name'));
  assert.equal(elements.informationReviewContent.querySelectorAll('script').length, 0);
  for (const [id, expected] of [['no-links', /No linked records/], ['not-submitted', /not been submitted/],
      ['pending', /pending or under review/], ['broker-offline', /Could not check broker links/]]) {
    elements.informationPatient.value = id; await elements.informationSearch.fire('submit');
    assert.equal(elements.localPatientResult.hidden, false);
    assert.match(elements.localPatientLinkageStatus.textContent, expected);
  }
  incoming = []; outgoing = [];
  await run('refreshInformation()');
  await elements.informationOutgoingTab.fire('click');
  assert.equal(elements.informationOutgoingPanel.hidden, false, 'Empty Sent tab still opens');
  assert.equal(elements.informationIncomingPanel.hidden, true);
  assert.match(elements.informationOutgoing.children[0].textContent, /No sent requests/);
  await elements.informationIncomingTab.fire('click');
  assert.match(elements.informationIncoming.children[0].textContent, /No pending requests/);
  await elements.informationReceivedTab.fire('click');
  assert.match(elements.informationReceived.children[0].textContent, /No received responses/);
  receivedHistory = [{id:'history-id',request_id:'sent-request',peer_site:'1',local_patient_id:'038',recorded_at:'2026-12-08T01:00:00Z',direction:'received',status:'received'}];
  await run('refreshInformation()');
  await elements.informationReceived.querySelectorAll('button')[0].fire('click');
  assert.ok(elements.informationReviewContent.querySelectorAll('dd').some(node => node.textContent === 'Received snapshot'));
  // A mismatched optional review dialog must not prevent the basic search binding.
  const partialElements = Object.fromEntries(Object.keys(elements).map(id => [id, new Element()]));
  const partialContext = vm.createContext({...context, document: {
    ...context.document,
    getElementById: id => id === 'informationReviewClose' ? null : partialElements[id],
    createElement: tag => new Element(tag)
  }});
  assert.throws(() => vm.runInContext(fs.readFileSync('frontend/app.js', 'utf8'), partialContext), /addEventListener/);
  partialElements.informationPatient.value = '038';
  await partialElements.informationSearch.fire('submit');
  assert.equal(partialElements.localPatientResult.hidden, false, 'Basic search survives an optional dialog bootstrap failure');
  await partialElements.informationOutgoingTab.fire('click');
  assert.equal(partialElements.informationOutgoingPanel.hidden, false, 'Empty tabs work despite optional-dialog startup failures');
  assert.match(partialElements.informationOutgoing.children[0].textContent, /No sent requests/);
  await partialElements.informationIncomingTab.fire('click');
  assert.equal(partialElements.informationIncomingPanel.hidden, false);

  const closeMarkup = html.match(/<button id="informationDialogClose"[^>]*>([^<]+)<\/button>/);
  assert.equal(closeMarkup[1], '×', 'Notification shows a close icon');
  elements.informationDialog.showModal(); await elements.informationDialogClose.fire('click');
  assert.equal(elements.informationDialog.open, false);
  console.log('Patient lookup UI passed: local search, request selections, cancellation, responder choices, close icon, paging, history and stale replies.');
})().catch(error => { console.error(error); process.exitCode = 1; });
