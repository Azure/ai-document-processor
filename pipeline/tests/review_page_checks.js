const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const elements = new Map();
function element(id) {
    if (!elements.has(id)) elements.set(id, {value: '', hidden: false, textContent: '', children: [],
        append(child) {this.children.push(child);}, replaceChildren() {this.children = [];}});
    return elements.get(id);
}
const buttons = ['approve', 'reject', 'retry', 'cancel'].map(action => ({dataset: {action}, disabled: false}));
const records = Object.fromEntries(['A', 'B'].map(id => [id, {id, document_name: id + '.pdf',
    status: 'awaiting_review', model_output: {}, history: [], approvals: []}]));
const calls = [], posted = new Map();
let handler;
const context = vm.createContext({document: {getElementById: element,
    querySelectorAll: () => buttons, createElement: () => element('new-' + Math.random())},
    fetch: async (url, options) => {calls.push({url, method: options.method});
        if (options.body) posted.set(url.split('/')[3], JSON.parse(options.body));
        return {ok: true, json: async () => handler(url, options)};},
    location: {search: ''}, URLSearchParams, setTimeout});
handler = url => url.includes('?') ? {items: [], next_cursor: null} : records[url.split('/').pop()];
const script = fs.readFileSync(path.join(__dirname, '..', 'review_page.html'), 'utf8').split('<script>')[1].split('</script>')[0];
vm.runInContext(script, context);
const run = code => vm.runInContext(code, context);
const tick = () => new Promise(resolve => setImmediate(resolve));
async function main() {
    await tick();
    await run("act(()=>show('A'))");
    let resolvePost;
    const post = new Promise(resolve => {resolvePost = resolve;});
    const normal = handler;
    handler = (url, options) => options.method === 'POST' ? post : normal(url);
    const submitting = buttons[0].onclick();
    await tick();
    await run("act(()=>show('B'))");
    assert.equal(element('title').textContent, 'B.pdf — awaiting_review');
    assert.equal(buttons[0].disabled, false);
    await run("act(()=>show('A'))");
    assert.equal(buttons[0].disabled, true, 'A remains disabled while its submission is in flight');
    await run("act(()=>show('B'))");
    resolvePost({accepted: true, confirmation: 'pending', command_id: 'A-command'});
    await submitting;
    assert.equal(element('title').textContent, 'B.pdf — awaiting_review');
    assert.equal(element('message').textContent, 'Updated.', 'late A receipt must not replace B message');
    assert.equal(buttons[0].disabled, false, 'A receipt must not disable B');
    await run("act(()=>show('A'))");
    assert.equal(buttons[0].disabled, true);
    assert.match(element('message').textContent, /confirmation pending/);
    assert.doesNotMatch(element('message').textContent, /Approved/);
    await buttons[0].onclick(); // Also refuse a programmatic click while pending.
    assert.equal(calls.filter(call => call.method === 'POST').length, 1);
    records.A.history.push({command_id: 'A-command'});
    await element('refresh').onclick();
    assert.equal(buttons[0].disabled, false);
    assert.equal(calls.filter(call => call.method === 'POST').length, 1, 'refresh must only GET');

    let resolveRead;
    const staleRead = new Promise(resolve => {resolveRead = resolve;});
    handler = url => url === '/api/reviews/A' ? staleRead : normal(url);
    const first = run("act(()=>show('A'))");
    await tick();
    await run("act(()=>show('B'))");
    resolveRead(records.A);
    await first;
    assert.equal(element('title').textContent, 'B.pdf — awaiting_review', 'stale GET cannot replace selected case');
    assert.equal(buttons[0].disabled, false);

    let resolveB, rejectA;
    const pendingB = new Promise(resolve => {resolveB = resolve;});
    const failingA = new Promise((resolve, reject) => {rejectA = reject;});
    handler = (url, options) => options.method === 'POST' ? pendingB : failingA;
    const submitB = buttons[0].onclick();
    await tick();
    const loadingA = run("act(()=>show('A'))");
    await tick();
    resolveB({accepted: true, confirmation: 'pending', command_id: 'B-command'});
    await submitB;
    assert.equal(buttons[0].disabled, true, 'late POST cannot enable actions while another case is loading');
    assert.equal(element('title').textContent, 'B.pdf — awaiting_review');
    rejectA(Error('Case read failed'));
    await loadingA;
    assert.equal(buttons[0].disabled, true, 'failed GET must not bind displayed B content to selected A');
    await buttons[0].onclick();
    assert.equal(calls.filter(call => call.method === 'POST').length, 2);
    handler = normal;
    await run("act(()=>show('A'))");
    assert.equal(buttons[0].disabled, false);
    await run("act(()=>show('B'))");
    assert.equal(buttons[0].disabled, true);
    assert.match(element('message').textContent, /B-command/);

    records.D = {id: 'D', document_name: 'D.pdf', status: 'awaiting_review', model_output: {total: 1},
        proposed_output: {total: 2}, proposed_by: 'one', history: [], approvals: [{actor: 'one'}], approvals_required: 2};
    await run("act(()=>show('D'))");
    assert.deepEqual(JSON.parse(element('output').value), {total: 2}, 'second approver sees the pending correction');
    assert.match(element('outputLabel').textContent, /correction by one/);
    await buttons[0].onclick();
    const approval = calls.filter(call => call.method === 'POST').pop();
    assert.equal(approval.url, '/api/reviews/D/decision');
    assert.equal(posted.get('D').corrected_output, undefined, 'plain approve releases exactly what was shown');

    records.E = {id: 'E', document_name: 'E.pdf', status: 'awaiting_review', model_output: {total: 1},
        content_fingerprint: '0123456789abcdef', history: [], approvals: [], approvals_required: 2};
    await run("act(()=>show('E'))");
    handler = (url, options) => {
        if (options.method !== 'POST') return normal(url);
        // Another approver's correction was applied first.
        Object.assign(records.E, {proposed_output: {total: 3}, proposed_by: 'two', content_fingerprint: 'fedcba9876543210'});
        return {accepted: true, confirmation: 'recorded', command_id: 'E-command', applied: false, not_applied: 'content_changed'};
    };
    await buttons[0].onclick();
    assert.equal(posted.get('E').based_on, '0123456789abcdef', 'plain approve names the content it was shown');
    assert.match(element('message').textContent, /content changed/);
    assert.deepEqual(JSON.parse(element('output').value), {total: 3}, 'the case reloads with the current content');
    handler = normal;
    await buttons[0].onclick();
    assert.equal(posted.get('E').based_on, 'fedcba9876543210');

    records.C = {id: 'C', document_name: 'C.pdf', status: 'needs_attention', model_output: null, history: [], approvals: []};
    await run("act(()=>show('C'))");
    assert.equal(element('title').textContent, 'C.pdf — needs_attention', 'a case without model output still loads');
    assert.equal(element('output').value, '');

    // The comment belongs to the case it was typed for.
    const comment = element('comment');
    for (const id of ['F', 'G']) records[id] = {id, document_name: id + '.pdf', status: 'awaiting_review',
        model_output: {total: 1}, history: [], approvals: [], approvals_required: 2};
    await run("act(()=>show('F'))");
    comment.value = 'fixed vendor';
    await run("act(()=>show('G'))");
    assert.equal(comment.value, '', 'a comment typed on F is not carried to G');
    comment.value = 'half typed';
    await element('refresh').onclick();
    assert.equal(comment.value, 'half typed', 'reloading the same case keeps the comment');
    records.G.content_fingerprint = '1111111111111111';
    handler = (url, options) => {
        if (options.method !== 'POST') return normal(url);
        records.G.content_fingerprint = '2222222222222222';
        return {accepted: true, confirmation: 'recorded', command_id: 'B-changed', applied: false, not_applied: 'content_changed'};
    };
    await buttons[0].onclick();
    assert.equal(posted.get('G').comment, 'half typed');
    assert.equal(comment.value, 'half typed', 'an approval that was not applied keeps the comment for the next one');
    handler = (url, options) => options.method === 'POST'
        ? {accepted: true, confirmation: 'recorded', command_id: 'B-recorded', applied: true} : normal(url);
    await buttons[0].onclick();
    assert.equal(posted.get('G').comment, 'half typed');
    assert.equal(comment.value, '', 'a recorded command clears its comment');
    let resolveLate;
    const late = new Promise(resolve => {resolveLate = resolve;});
    handler = (url, options) => options.method === 'POST' ? late : normal(url);
    comment.value = 'for G';
    const lateB = buttons[0].onclick();
    await tick();
    await run("act(()=>show('F'))");
    comment.value = 'for F';
    resolveLate({accepted: true, confirmation: 'pending', command_id: 'B-pending'});
    await lateB;
    assert.equal(comment.value, 'for F', "G's receipt does not clear the comment typed on F");
    await run("act(()=>show('G'))");
    assert.equal(comment.value, '');
    records.H = {...records.F, id: 'H', document_name: 'H.pdf'};
    await run("act(()=>show('H'))");
    comment.value = 'pending one';
    handler = (url, options) => options.method === 'POST'
        ? {accepted: true, confirmation: 'pending', command_id: 'H-pending'} : normal(url);
    await buttons[0].onclick();
    assert.equal(posted.get('H').comment, 'pending one');
    assert.equal(comment.value, '', 'an accepted command awaiting confirmation clears its comment');
    handler = normal;
}
main().catch(error => {console.error(error); process.exitCode = 1;});
