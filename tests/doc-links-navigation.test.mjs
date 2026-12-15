import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtempSync, readFileSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {after, test} from 'node:test';
import {fileURLToPath} from 'node:url';
import vm from 'node:vm';

const repoRoot = fileURLToPath(new URL('..', import.meta.url));
let tempDir = null;
const patchedRoot = process.env.DOC_LINKS_PATCHED_QML_DIR || (() => {
    tempDir = mkdtempSync(join(tmpdir(), 'doc-links-nav-'));
    execFileSync('python3', [
        join(repoRoot, 'verify_patches.py'),
        '--emit-dir', tempDir,
    ], {stdio: 'pipe'});
    return tempDir;
})();

after(() => {
    if (tempDir) rmSync(tempDir, {recursive: true, force: true});
});

function readPatched(rel) {
    return readFileSync(join(patchedRoot, rel), 'utf8');
}

const docViewQml = readPatched('qml/device/view/documentview/DocumentView.qml');
const docViewPagesQml = readPatched('qml/device/view/documentview/DocumentViewPages.qml');
const tocSidebarQml = readPatched('qml/device/view/documentview/TocSidebar.qml');
const navigatorQml = readPatched('qml/device/view/Navigator.qml');
const sceneViewQml = readPatched('qml/device/view/documentview/DeviceSceneView.qml');
const toolbarQml = readPatched('qml/device/view/documentview/Toolbar.qml');
const settingsMenuQml = readPatched('qml/device/view/documentview/SettingsMenu.qml');
const moreToolsMenuQml = readPatched('qml/device/view/documentview/MoreToolsMenu.qml');
const combinedQml = [docViewQml, docViewPagesQml, tocSidebarQml, navigatorQml].join('\n');

function extractBraceBlock(source, anchorRe) {
    const m = anchorRe.exec(source);
    assert.ok(m, `missing block matching ${anchorRe}`);
    const openIdx = source.indexOf('{', m.index + m[0].length - 1);
    assert.ok(openIdx >= 0, `missing opening brace for ${anchorRe}`);
    let depth = 0;
    let inStr = null;
    for (let i = openIdx; i < source.length; ++i) {
        const ch = source[i];
        if (inStr) {
            if (ch === '\\') { ++i; continue; }
            if (ch === inStr) inStr = null;
            continue;
        }
        if (ch === '"' || ch === "'" || ch === '`') { inStr = ch; continue; }
        if (ch === '/' && source[i + 1] === '/') {
            const nl = source.indexOf('\n', i);
            i = nl < 0 ? source.length : nl;
            continue;
        }
        if (ch === '{') ++depth;
        else if (ch === '}') {
            --depth;
            if (depth === 0) return source.slice(m.index, i + 1).trim();
        }
    }
    throw new Error(`unclosed brace block for ${anchorRe}`);
}

function fnBlock(source, name) {
    return extractBraceBlock(source, new RegExp(`function\\s+${name}\\s*\\([^)]*\\)\\s*\\{`));
}

function handlerBody(source, name) {
    const raw = extractBraceBlock(source, new RegExp(`${name}\\s*:\\s*\\{`));
    return raw.slice(raw.indexOf('{'));
}

function session() {
    const queue = [];
    let opened, message;
    const c = vm.createContext({
        linkViewGeneration: 0, currentPage: 0, activeLinkBackStack: [], tocEntries: {}, tocLoading: false,
        Qt: {callLater: fn => queue.push(fn)}, qsTr: s => ({arg: () => s, toString: () => s}),
        Library: {entryForId: id => ({id})},
        navigator: {
            openDocument: (entry, page) => { opened = [entry.id, page]; },
            explorer: {open: id => { opened = [id]; }},
        },
        LibraryController: {setLastOpenedPage() {}},
        showNotification: msg => { message = msg; },
        sceneView: {goToPage: page => { c.currentPage = page; }},
        loadToc() {}, tocLoadEntries() {}, linkLoadEntries() {},
        tocSaveEntries() {}, linkRemoveEntriesForXref() {},
        linkedNoteCancelOnDocumentChange() {},
        linkNormalizeAnchor() {}, close() {}, console: {log() {}},
        DocumentType: {Notebook: 'notebook', PDF: 'pdf', EPub: 'epub'},
        _nativeTocLoaded: true, lastDocAvailable: true, lastDocPreviousDocId: 'previous',
    });
    c.root = c.documentView = c;
    for (const [src, name] of [
        [docViewQml, 'tocNavigateToCrossDoc'],
        [docViewQml, 'tocNavigateBackFromLinkedDoc'],
        [docViewQml, 'tocStartCrossDocSelection'],
        [docViewQml, 'tocAddEntry'],
        [docViewQml, 'tocRenameEntry'],
        [docViewQml, 'tocDeleteEntry'],
        [docViewQml, 'tocSetEntryLevel'],
        [docViewQml, 'tocCanMove'],
        [docViewQml, 'tocMoveEntry'],
        [docViewQml, 'tocBuildModel'],
        [docViewQml, 'lastDocBuildSidebarEntry'],
        [docViewQml, 'lastDocOpenPreviousDocument'],
        [navigatorQml, 'cancelCrossDocTocSelection'],
        [docViewPagesQml, 'onTocSetLevel'],
        [docViewPagesQml, 'tocShowView'],
    ]) {
        vm.runInContext(fnBlock(src, name), c);
    }
    vm.runInContext('function changed() ' + handlerBody(docViewQml, 'onDocumentChanged'), c);
    function open(id, page = 0) {
        c.document = id && {
            id, pageCount: 8, fileType: 'notebook',
            idForPage: n => id + '-' + n,
            pageForId: key => key.startsWith(id + '-') ? Number(key.slice(id.length + 1)) : -1,
        };
        c.currentPage = page;
        c.currentPageId = c.document?.idForPage(page);
        c.changed();
    }
    function arrive() {
        assert.ok(opened);
        const target = opened;
        opened = null;
        open(null);
        open(...target);
    }
    function drain() { while (queue.length) queue.shift()(); }
    for (const prop of ['crossDocTocSelection', 'pendingLinkVisit']) {
        Object.defineProperty(c, prop, {get: () => c.navigator[prop], set: v => { c.navigator[prop] = v; }});
    }
    return {c, open, arrive, drain, get opened() { return opened; }, get message() { return message; }};
}

test('numeric and page-ID targets, picker cancel, and Back to both source pages', () => {
    const s = session(), {c} = s;
    s.open('a', 2);
    c.tocNavigateToCrossDoc('xref:b', 'b', '3');
    s.arrive(); s.drain(); assert.equal(c.currentPage, 3);
    c.tocNavigateToCrossDoc('xref:c', 'c', 'c-5');
    s.arrive(); s.drain(); assert.equal(c.currentPage, 5);
    c.tocStartCrossDocSelection();
    s.open(null);
    s.open('picker');
    c.cancelCrossDocTocSelection();
    s.arrive(); s.drain();
    for (const [doc, page] of [['c', 5], ['b', 3], ['a', 2]]) {
        assert.deepEqual([c.document.id, c.currentPage], [doc, page]);
        c.tocNavigateBackFromLinkedDoc();
        if (s.opened) { s.arrive(); s.drain(); }
    }
    assert.equal(c.activeLinkBackStack.length, 0);
});

test('only the most recent 32 returns survive, and none survive restart', () => {
    const s = session();
    s.open('d0');
    for (let i = 1; i <= 40; ++i) {
        s.c.tocNavigateToCrossDoc('xref', 'd' + i, '1'); s.arrive(); s.drain();
    }
    assert.equal(s.c.activeLinkBackStack.length, 32);
    assert.equal(s.c.activeLinkBackStack[0].docId, 'd8');
    const restarted = session(); restarted.open('d40');
    restarted.c.tocNavigateBackFromLinkedDoc();
    assert.ok(!restarted.opened);
});

test('close, unrelated arrival, and reopening the same ID invalidate queued actions', () => {
    const s = session(), {c} = s;
    s.open('a'); c.tocNavigateToCrossDoc('xref', 'b', '5'); s.open('other'); s.open('b', 1);
    s.drain(); assert.equal(c.activeLinkBackStack.length, 0); assert.equal(c.currentPage, 1);
    c.tocNavigateToCrossDoc('xref', 'a', '5'); s.arrive();
    s.open(null); s.open('a', 2); s.drain(); assert.equal(c.currentPage, 2);
    c.tocNavigateToCrossDoc('xref', 'b', '4'); s.arrive(); s.drain();
    s.open('a'); Object.values(s.message).find(v => typeof v === 'function')();
    assert.ok(!s.opened);
    c.tableOfContentsLoader = {item: {view: {contentY: 9}}};
    c.tocSetEntryLevel = () => {};
    c.onTocSetLevel('toc:shared', 2);
    s.open('b'); c.tableOfContentsLoader.item.view.contentY = 3;
    s.drain(); assert.equal(c.tableOfContentsLoader.item.view.contentY, 3);
});

test('reorder beside Last document, reload saved entries, then open shortcut', () => {
    const s = session(), {c} = s;
    s.open('a');
    c.tocEntries = {'xref:a': {targetDocId: 'alpha'}, 'xref:b': {targetDocId: 'beta', afterEntry: 'xref:a'}};
    c.tocEntriesChanged = () => c.tocBuildModel();
    const order = () => Array.from(c.tocModel, row => row.pageId);
    c.tocBuildModel();
    assert.deepEqual(order(), ['last-doc', 'xref:a', 'xref:b']);
    c.tocMoveEntry('xref:a', -1); c.tocMoveEntry('last-doc', 1);
    c.tocMoveEntry('xref:b', -1);
    const reopened = session(); reopened.open('a');
    reopened.c.tocEntries = JSON.parse(JSON.stringify(c.tocEntries));
    reopened.c.tocBuildModel();
    assert.deepEqual(Array.from(reopened.c.tocModel, row => row.pageId), ['last-doc', 'xref:b', 'xref:a']);
    reopened.c.lastDocOpenPreviousDocument(); assert.deepEqual(reopened.opened, ['previous']);
});

test('focus loss cannot cancel editing the same entry key after switching notebooks', () => {
    const s = session(), {c} = s;
    s.open('a');
    vm.runInContext('function focusChanged() ' + handlerBody(tocSidebarQml, 'onActiveFocusChanged'), c);
    c.focus = false;
    c.tocDelegate = {isEditing: true};
    c.nameInput = {};
    c.tableOfContents = {editingPageId: 'xref:shared'};
    c.entryPageId = c.tableOfContents.editingPageId;
    c.focusChanged();
    s.open('b');
    c._newCrossDocXrefKey = c.entryPageId;
    let deletes = 0;
    c.tocDeleteEntry = () => { ++deletes; };
    s.drain(); assert.equal(deletes, 0);
    assert.equal(c.tableOfContents.editingPageId, c.entryPageId);
    c.focusChanged(); s.drain(); assert.equal(deletes, 1);
});

test('reused editor ignores focus queued by the previous document', () => {
    const s = session(), {c} = s;
    s.open('a');
    c.tocDelegate = c;
    let focuses = 0;
    c.nameInput = {forceActiveFocus: () => { ++focuses; }};
    vm.runInContext(fnBlock(tocSidebarQml, 'focusEditorLater'), c);
    vm.runInContext('function editChanged() ' + handlerBody(tocSidebarQml, 'onIsEditingChanged'), c);
    c.entryPageId = 'xref:shared'; c.entryName = 'Title'; c.isEditing = true;
    c.editChanged(); s.open('b'); s.drain(); assert.equal(focuses, 0);
    c.editChanged(); s.drain(); assert.equal(focuses, 1);
});

test('moving past the second heading on one PDF page survives reopen', () => {
    const s = session(), {c} = s;
    s.open('pdf');
    c.document.fileType = 'pdf';
    c._nativeTocModel = [{page: 0, name: 'Title'}, {page: 0, name: 'Chapter'}];
    c.tocEntries = {'xref:a': {targetDocId: 'target'}};
    c.tocEntriesChanged = () => c.tocBuildModel();
    c.tocBuildModel();
    c.tocMoveEntry('xref:a', 1); c.tocMoveEntry('xref:a', 1);
    c.tocEntries = JSON.parse(JSON.stringify(c.tocEntries)); c.tocBuildModel();
    assert.deepEqual(Array.from(c.tocModel, r => r.pageId), ['last-doc', 'pdf-0', 'pdf-0', 'xref:a']);
});

test('a late marker read cannot replace the destination in a reopened notebook', () => {
    const s = session(), {c} = s, reads = [];
    c._linkStates = {}; c._linkSeq = 0; c._linkActiveDocId = '';
    c.linkStorageError = ''; c.linkStorageErrorDocId = ''; c.linkLoading = false;
    c.Values = {
        linkReadEntries: (_, callback) => reads.push(callback),
        linkNormalizeRawEntry: entry => entry ? Object.assign({}, entry) : null,
        linkParseRawPayload: (_, raw) => ({ok: true, state: 'present', entries: JSON.parse(raw)}),
    };
    c.linkRefreshCurrentPageMarkers = () => {};
    for (const fn of ['linkCloneEntriesMap', 'linkGetState', 'linkApplyEdits', 'linkSyncActiveView',
        'linkClearStorageError', 'linkStartLoadForDoc', 'linkLoadEntries', 'linkHandleReadResult']) {
        vm.runInContext(fnBlock(docViewQml, fn), c);
    }
    const payload = targetDocId => ({ok: true, state: 'present', raw: JSON.stringify({'link:a': {sourcePageId: 'a-0', targetDocId}})});
    s.open('a');
    reads[0](payload('initial'));
    assert.equal(c.linkEntries['link:a'].targetDocId, 'initial');
    s.open(null); s.open('a');
    reads[0](payload('stale-while-loading'));
    reads[1](payload('latest'));
    reads[0](payload('stale-after-ready'));
    assert.equal(c.linkEntries['link:a'].targetDocId, 'latest');
});

test('keyboard resize scrolls only the sidebar that requested it', () => {
    const s = session(), {c} = s;
    let scrolls = 0;
    c.tableOfContents = {editingPageId: 'xref:shared', tocScrollEditingIntoView() { ++scrolls; }};
    vm.runInContext(fnBlock(tocSidebarQml, 'onKeyboardRectangleChanged'), c);
    s.open('a'); c.onKeyboardRectangleChanged(); s.open('b'); s.drain();
    assert.equal(scrolls, 0);
    c.onKeyboardRectangleChanged(); s.drain(); assert.equal(scrolls, 1);
});

test('dead sidebar branches are removed while Last document, Better ToC actions, and Back chip remain intact', () => {
    const docLinksSource = readFileSync(join(repoRoot, 'files/docLinks.qmd'), 'utf8');
    for (const dead of [
        'link_section', 'link_back', 'link_empty',
        'isLinkSection', 'isLinkBackEntry', 'isLinkEmptyEntry',
        'tocRefreshSidebarModel',
    ]) {
        assert.ok(!combinedQml.includes(dead), `dead symbol ${dead} must not exist in patched QML`);
        assert.ok(!docLinksSource.includes(dead), `dead symbol ${dead} must not exist in docLinks.qmd`);
    }

    assert.match(sceneViewQml, /id:\s*linkBackChip/);
    assert.match(sceneViewQml, /tocNavigateBackFromLinkedDoc\(\)/);

    assert.match(toolbarQml, /tocShowView/);
    assert.match(settingsMenuQml, /tocAddEntry|tocStartCrossDocSelection|tocShowView/);
    assert.match(moreToolsMenuQml, /tocShowView/);

    const s = session(), {c} = s;
    s.open('a', 1);
    const calls = [];
    c.lastDocOpenPreviousDocument = () => calls.push(['last_doc']);
    c.tocNavigateToCrossDoc = (k, d, p) => calls.push(['xref', k, d, p]);
    c.tableOfContents = {pageSelected: p => calls.push(['page', p])};
    vm.runInContext(fnBlock(tocSidebarQml, 'activateEntry'), c);

    c.tocDelegate = {isLastDocEntry: true, isCrossDoc: false};
    c.entryPageId = 'last-doc';
    c.modelData = {page: -1};
    c.activateEntry();

    c.tocDelegate = {isLastDocEntry: false, isCrossDoc: true};
    c.entryPageId = 'xref:1';
    c.modelData = {targetDocId: 'target-doc', targetPageKey: 'tp-2', page: -1};
    c.activateEntry();

    c.tocDelegate = {isLastDocEntry: false, isCrossDoc: false};
    c.entryPageId = 'a-4';
    c.modelData = {page: 4};
    c.activateEntry();

    assert.deepEqual(calls, [
        ['last_doc'],
        ['xref', 'xref:1', 'target-doc', 'tp-2'],
        ['page', 4],
    ]);

    c.tocEntriesChanged = () => c.tocBuildModel();
    c.tocBuildModel();
    c.tocAddEntry('a-2', 'Chapter 1');
    const addedKey = Object.keys(c.tocEntries).find(k => k.startsWith('toc:'));
    assert.ok(addedKey, 'tocAddEntry creates a toc: entry');
    assert.equal(c.tocEntries[addedKey].name, 'Chapter 1');
    c.tocRenameEntry(addedKey, 'Chapter One');
    assert.equal(c.tocEntries[addedKey].name, 'Chapter One');
    c.tocSetEntryLevel(addedKey, 2);
    assert.equal(c.tocEntries[addedKey].level, 2);
    assert.equal(c.tocModel[0].pageId, 'last-doc');
    assert.equal(c.tocModel[1].pageId, addedKey);
    c.tocDeleteEntry(addedKey);
    assert.equal(c.tocEntries[addedKey], undefined);
    c.tableOfContentsLoader = {active: false};
    c.tocShowView(true);
    assert.equal(c.tocFromToolbar, true);
    assert.equal(c.tableOfContentsLoader.active, true);
});

test('Link to document survives intermediate null document transition and saves link marker', () => {
    const s = session(), {c} = s;
    const savedLinks = [];
    c.linkNormalizeAnchor = a => a;
    c.tocAddCrossDocEntry = (label, targetDocId, targetPageKey, targetDocName, sourcePage) => {
        c.tocEntries['xref:new'] = {name: label, targetDocId, targetPageKey, targetDocName, sourcePage};
        return 'xref:new';
    };
    c.linkAddEntryFromPending = (pending, xrefKey) => savedLinks.push({pending, xrefKey});
    c.tocStartEditingEntry = () => {};
    c.tableOfContentsLoader = {active: false};
    c.pages = c;
    c.docViewPages = c;
    c.root = c.documentView = c;
    for (const name of ['tocCompleteCrossDocSelection', 'tocTryShowPendingCrossDoc']) {
        vm.runInContext(fnBlock(docViewQml, name), c);
    }
    s.open('source', 3);
    c.tocStartCrossDocSelection({x: 0.2, y: 0.3, w: 0.1, h: 0.05, space: 'page'});
    s.open(null);
    s.open('target', 1);
    c.tocCompleteCrossDocSelection('target', 'target-1', 'Target Doc');
    s.arrive();
    c.tocTryShowPendingCrossDoc();
    assert.equal(savedLinks.length, 1);
    assert.equal(savedLinks[0].xrefKey, 'xref:new');
    assert.equal(savedLinks[0].pending.sourceDocId, 'source');
    assert.equal(savedLinks[0].pending.targetDocId, 'target');
    assert.equal(savedLinks[0].pending.sourcePageId, 'source-3');
    assert.equal(savedLinks[0].pending.sourceAnchor.x, 0.2);
});
