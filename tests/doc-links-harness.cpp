#include <algorithm>
#include <cstring>
#include <functional>
#include <iostream>
#include <memory>
#include <string>
#include <vector>

#include <sys/stat.h>

#include <QByteArray>
#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QEventLoop>
#include <QFile>
#include <QFileInfo>
#include <QGuiApplication>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMetaObject>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QPointingDevice>
#include <QQmlComponent>
#include <QQmlEngine>
#include <QQmlError>
#include <QQmlNetworkAccessManagerFactory>
#include <QQuickItem>
#include <QQuickView>
#include <QRegularExpression>
#include <QSettings>
#include <QTemporaryDir>
#include <QTimer>
#include <QUuid>
#include <QtMath>
#include <qpa/qwindowsysteminterface.h>

using namespace Qt::StringLiterals;

namespace {

const QByteArray kRmHeader = "reMarkable .lines file, version=6          ";
int gFailures = 0;
int gQmlLogCount = 0;
QtMessageHandler gPrevMsgHandler = nullptr;

void harnessMessageHandler(QtMsgType type, const QMessageLogContext &ctx, const QString &msg)
{
    const bool isQmlCategory = ctx.category && std::strcmp(ctx.category, "qml") == 0;
    if (isQmlCategory || msg.contains(u"doc-links"_s)) {
        ++gQmlLogCount;
    }
    if (gPrevMsgHandler) {
        gPrevMsgHandler(type, ctx, msg);
    }
}

void resetQmlLogCounters()
{
    gQmlLogCount = 0;
}

bool check(bool cond, const std::string &name, const std::string &detail = "assertion failed")
{
    if (cond) {
        std::cout << "ok    " << name << "\n";
        return true;
    }
    std::cerr << "FAIL  " << name << ": " << detail << "\n";
    ++gFailures;
    return false;
}

QByteArray readRaw(const QString &path)
{
    QFile f(path);
    return f.open(QIODevice::ReadOnly) ? f.readAll() : QByteArray();
}

bool writeRaw(const QString &path, const QByteArray &data)
{
    QDir().mkpath(QFileInfo(path).absolutePath());
    QFile f(path);
    if (!f.open(QIODevice::WriteOnly | QIODevice::Truncate))
        return false;
    const bool ok = f.write(data) == data.size();
    f.close();
    return ok;
}

QByteArray linksPayload(const QJsonObject &entries)
{
    return kRmHeader + QJsonDocument(entries).toJson(QJsonDocument::Compact);
}

QJsonObject parseLinksFile(const QString &path)
{
    const QByteArray raw = readRaw(path);
    if (!raw.startsWith(kRmHeader))
        return {};
    QJsonParseError err{};
    const QJsonDocument doc = QJsonDocument::fromJson(raw.mid(kRmHeader.size()), &err);
    return (err.error == QJsonParseError::NoError && doc.isObject()) ? doc.object() : QJsonObject{};
}

QJsonObject sampleLink(const QString &pageId, const QString &xref, const QString &targetDoc, double x = 0.1)
{
    return {
        { u"sourcePageId"_s, pageId },
        { u"sourcePage"_s, 0 },
        { u"xrefKey"_s, xref },
        { u"targetDocId"_s, targetDoc },
        { u"targetPageKey"_s, u"tp-1"_s },
        { u"targetDocName"_s, u"Target "_s + targetDoc },
        { u"anchorX"_s, x },
        { u"anchorY"_s, 0.2 },
        { u"anchorW"_s, 0.12 },
        { u"anchorH"_s, 0.06 },
        { u"anchorSpace"_s, u"page"_s },
        { u"createdAt"_s, u"2026-04-15T12:00:00.000Z"_s }
    };
}

void pump(int ms = 30)
{
    QEventLoop loop;
    QTimer::singleShot(ms, &loop, &QEventLoop::quit);
    loop.exec();
}

bool waitUntil(const std::function<bool()> &pred, int timeoutMs = 1500)
{
    if (pred())
        return true;
    QEventLoop loop;
    QTimer poll, deadline;
    bool ok = false;
    deadline.setSingleShot(true);
    QObject::connect(&poll, &QTimer::timeout, [&]() {
        if (pred()) { ok = true; loop.quit(); }
    });
    QObject::connect(&deadline, &QTimer::timeout, &loop, &QEventLoop::quit);
    poll.start(10);
    deadline.start(timeoutMs);
    loop.exec();
    return ok;
}

struct ExtractedQml {
    QString storageBody;
    QString controllerBody;
    QString errorChipBody;
    QString sceneMarkersBody;
    QString sceneSelectionBody;
    QString popoutBody;
};

QString trimTrailingBrace(QString text)
{
    const auto brace = text.lastIndexOf(QLatin1Char('}'));
    if (brace > 0) text = text.left(brace);
    return text;
}

QString replaceWord(QString text, const QString &from, const QString &to)
{
    const QRegularExpression re(u"\\b"_s + QRegularExpression::escape(from) + u"\\b"_s);
    return text.replace(re, to);
}

ExtractedQml extractProductionQml(const QString &patchedQmlDir)
{
    ExtractedQml out;
    const QString valuesQml = QString::fromUtf8(readRaw(patchedQmlDir + u"/qml/common/Values.qml"_s));
    const QString docViewQml = QString::fromUtf8(readRaw(patchedQmlDir + u"/qml/device/view/documentview/DocumentView.qml"_s));
    const QString sceneQml = QString::fromUtf8(readRaw(patchedQmlDir + u"/qml/device/view/documentview/DeviceSceneView.qml"_s));

    const auto sProp = valuesQml.indexOf(u"property string linkFilePath:"_s);
    if (sProp >= 0) {
        out.storageBody = trimTrailingBrace(valuesQml.mid(sProp));
    }

    const auto cStart = docViewQml.indexOf(u"property int linkViewGeneration: 0"_s);
    const auto cBackStart = docViewQml.indexOf(u"function tocNavigateBackFromLinkedDoc("_s, cStart);
    const auto cCreateStart = docViewQml.indexOf(u"function tocCreateLinkedNotebook("_s, cBackStart);
    const auto cEnd = docViewQml.indexOf(u"function tocCanMove("_s, cCreateStart);
    if (cStart >= 0 && cBackStart > cStart && cCreateStart > cBackStart && cEnd > cCreateStart) {
        QString ctrl = docViewQml.mid(cStart, cBackStart - cStart) + QLatin1Char('\n')
            + docViewQml.mid(cCreateStart, cEnd - cCreateStart);
        ctrl = replaceWord(ctrl, u"Values"_s, u"storage"_s);
        ctrl = replaceWord(ctrl, u"showNotification"_s, u"notifyToast"_s);
        ctrl.replace(u"{ message: msg }"_s, u"{ text: msg }"_s);
        ctrl = replaceWord(ctrl, u"root"_s, u"ctrl"_s);
        out.controllerBody = ctrl;
    }

    const auto chipStart = sceneQml.indexOf(u"readonly property string linkStorageErrorText:"_s);
    const auto chipEnd = sceneQml.indexOf(u"Repeater {\n        id: sourceDocumentLinkMarkers"_s, chipStart);
    if (chipStart >= 0 && chipEnd > chipStart) {
        QString chip = sceneQml.mid(chipStart, chipEnd - chipStart);
        chip = replaceWord(chip, u"documentView"_s, u"ctrl"_s);
        chip = replaceWord(chip, u"navigator"_s, u"navStub"_s);
        out.errorChipBody = chip;
    }

    const auto vpStart = sceneQml.indexOf(u"property int linkMarkerViewportRevision:"_s);
    const auto selStart = sceneQml.indexOf(u"property var docLinksMovePreview:"_s, vpStart);
    if (vpStart >= 0 && selStart > vpStart) {
        QString scene = sceneQml.mid(vpStart, selStart - vpStart);
        scene = replaceWord(scene, u"documentView"_s, u"ctrl"_s);
        scene = replaceWord(scene, u"navigator"_s, u"navStub"_s);
        scene = replaceWord(scene, u"root"_s, u"sceneRoot"_s);
        out.sceneMarkersBody = scene;

        QString selScene = trimTrailingBrace(sceneQml.mid(selStart));
        selScene = replaceWord(selScene, u"controller"_s, u"selectionApi"_s);
        selScene = replaceWord(selScene, u"currentLayer"_s, u"selectionLayer"_s);
        selScene = replaceWord(selScene, u"root"_s, u"sceneRoot"_s);
        selScene = replaceWord(selScene, u"documentView"_s, u"ctrl"_s);
        selScene = replaceWord(selScene, u"navigator"_s, u"navStub"_s);
        out.sceneSelectionBody = selScene;
    }

    const auto popId = sceneQml.indexOf(u"id: selectionPopout"_s);
    const auto popHandlerStart = sceneQml.indexOf(u"onLinkToDocument:"_s, popId);
    const auto popEnd = sceneQml.indexOf(u"readonly property bool linkBackGestureAvailable:"_s, popHandlerStart);
    if (popId >= 0 && popHandlerStart > popId && popEnd > popHandlerStart) {
        QString pop = trimTrailingBrace(sceneQml.mid(popHandlerStart, popEnd - popHandlerStart));
        pop = replaceWord(pop, u"root"_s, u"sceneRoot"_s);
        pop = replaceWord(pop, u"documentView"_s, u"ctrl"_s);
        out.popoutBody = pop;
    }
    return out;
}

class ControlledReply : public QNetworkReply {
    Q_OBJECT
public:
    ControlledReply(QNetworkAccessManager::Operation op, const QNetworkRequest &req, QObject *parent = nullptr)
        : QNetworkReply(parent)
    {
        setOperation(op);
        setRequest(req);
        setUrl(req.url());
        open(QIODevice::ReadOnly);
    }

    void completeGet(const QByteArray &data, bool exists)
    {
        m_data = data;
        m_pos = 0;
        if (exists && !data.isEmpty())
            setAttribute(QNetworkRequest::HttpStatusCodeAttribute, 200);
        if (exists) {
            setHeader(QNetworkRequest::ContentLengthHeader, data.size());
            setRawHeader("Last-Modified", "Thu, 10 Dec 2026 00:00:00 GMT");
        }
        emit metaDataChanged();
        if (!m_data.isEmpty()) emit readyRead();
        setFinished(true);
        emit finished();
    }

    void completePut() { setFinished(true); emit finished(); }
    void abort() override {}
    qint64 bytesAvailable() const override { return m_data.size() - m_pos + QNetworkReply::bytesAvailable(); }

protected:
    qint64 readData(char *dst, qint64 max) override
    {
        const qint64 avail = m_data.size() - m_pos;
        if (avail <= 0) return -1;
        const qint64 n = std::min(avail, max);
        std::memcpy(dst, m_data.constData() + m_pos, static_cast<size_t>(n));
        m_pos += n;
        return n;
    }

private:
    QByteArray m_data;
    qint64 m_pos = 0;
};

struct FaultRule {
    QNetworkAccessManager::Operation op;
    QString needle;
    enum Kind { DelayReal, TearPut, FailPutNoTouch } kind;
    int tearBytes = 0;
    int remaining = 1;
};

struct HeldRequest {
    ControlledReply *reply = nullptr;
    QNetworkAccessManager::Operation op = QNetworkAccessManager::GetOperation;
    QString localPath;
    QByteArray putBody;
};

class FaultController {
public:
    std::vector<FaultRule> rules;
    std::vector<HeldRequest> held;
    int linksPutCount = 0;

    void clear() { rules.clear(); held.clear(); linksPutCount = 0; }
    void resetCounts() { linksPutCount = 0; }
    void delay(QNetworkAccessManager::Operation op, const QString &needle, int n = 1) { rules.push_back({ op, needle, FaultRule::DelayReal, 0, n }); }
    void tearPut(const QString &needle, int bytes, int n = 1) { rules.push_back({ QNetworkAccessManager::PutOperation, needle, FaultRule::TearPut, bytes, n }); }
    void failPut(const QString &needle, int n = 1) { rules.push_back({ QNetworkAccessManager::PutOperation, needle, FaultRule::FailPutNoTouch, 0, n }); }

    bool release(const QString &needle = {})
    {
        for (auto it = held.begin(); it != held.end(); ++it) {
            if (!needle.isEmpty() && !it->localPath.contains(needle)) continue;
            HeldRequest req = *it;
            held.erase(it);
            if (req.op == QNetworkAccessManager::GetOperation) {
                QFile f(req.localPath);
                if (f.open(QIODevice::ReadOnly)) req.reply->completeGet(f.readAll(), true);
                else req.reply->completeGet({}, false);
            } else if (req.op == QNetworkAccessManager::PutOperation) {
                writeRaw(req.localPath, req.putBody);
                req.reply->completePut();
            }
            return true;
        }
        return false;
    }
};

class FaultInjectNAM : public QNetworkAccessManager {
    Q_OBJECT
public:
    FaultInjectNAM(FaultController *faults, QObject *parent = nullptr)
        : QNetworkAccessManager(parent), m_faults(faults) {}

protected:
    QNetworkReply *createRequest(Operation op, const QNetworkRequest &req, QIODevice *out) override
    {
        const QString urlStr = req.url().toString();
        if (m_faults && op == PutOperation && urlStr.endsWith(u"/links.rm"_s)) {
            ++m_faults->linksPutCount;
        }
        if (m_faults) {
            for (auto &rule : m_faults->rules) {
                if (rule.remaining <= 0 || rule.op != op || !urlStr.contains(rule.needle)) continue;
                --rule.remaining;
                const QString localPath = req.url().toLocalFile();
                const QByteArray body = (op == PutOperation && out) ? out->readAll() : QByteArray();
                auto *reply = new ControlledReply(op, req, this);
                if (rule.kind == FaultRule::DelayReal) {
                    m_faults->held.push_back({ reply, op, localPath, body });
                } else {
                    if (rule.kind == FaultRule::TearPut) writeRaw(localPath, body.left(rule.tearBytes));
                    QTimer::singleShot(0, reply, &ControlledReply::completePut);
                }
                return reply;
            }
        }
        return QNetworkAccessManager::createRequest(op, req, out);
    }

private:
    FaultController *m_faults = nullptr;
};

class FaultNAMFactory : public QQmlNetworkAccessManagerFactory {
public:
    explicit FaultNAMFactory(FaultController *faults) : m_faults(faults) {}
    QNetworkAccessManager *create(QObject *parent) override { return new FaultInjectNAM(m_faults, parent); }

private:
    FaultController *m_faults = nullptr;
};

class Session {
public:
    Session(const ExtractedQml &code, const QString &xochitlRoot, const QString &journalPath, FaultController *faults)
        : m_factory(faults)
    {
        m_engine.setNetworkAccessManagerFactory(&m_factory);
        const QString qml = uR"QML(
import QtQml
import QtQuick
import QtCore 6.5

Item {
    id: host
    width: 800; height: 1000
    property var navStub: ({ crossDocTocSelection: null })
    property Item linkBackChip: Item { visible: false }
    property var toasts: []
    property var tocCrossDocEntries: []
    property var navigations: []
    function notifyToast(payload) {
        toasts.push(payload && payload.text ? String(payload.text) : "");
    }

    Item { id: storage; %1 }
    Item {
        id: ctrl
        property var document: null
        property int currentPage: 0
        property string currentPageId: ""
        function tocAddCrossDocEntry(label, targetDocId, targetPageKey, targetDocName, overridePage) {
            var key = "xref:test-" + (host.tocCrossDocEntries.length + 1);
            host.tocCrossDocEntries.push({
                key: key,
                label: String(label || ""),
                targetDocId: String(targetDocId || ""),
                targetPageKey: String(targetPageKey || ""),
                targetDocName: String(targetDocName || ""),
                overridePage: overridePage
            });
            return key;
        }
        function tocDeleteEntry(key) {
            host.tocCrossDocEntries = host.tocCrossDocEntries.filter(function (entry) { return entry.key !== key; });
        }
        function tocNavigateToCrossDoc(xrefKey, targetDocId, targetPageKey) {
            host.navigations.push({
                xrefKey: String(xrefKey || ""),
                targetDocId: String(targetDocId || ""),
                targetPageKey: String(targetPageKey || "")
            });
        }
        %2
    }
    %3

    function openDoc(docId, pages, incomplete) {
        ctrl.currentPage = 0;
        ctrl.currentPageId = (!incomplete && pages && pages.length > 0) ? pages[0] : "";
        ctrl.document = docId ? {
            id: docId, pages: pages || [], incomplete: !!incomplete,
            pageForId: function(pid) { return this.incomplete ? -1 : this.pages.indexOf(pid); },
            idForPage: function(i) { return (!this.incomplete && i >= 0 && i < this.pages.length) ? this.pages[i] : ""; }
        } : null;
        ctrl.linkViewGeneration += 1;
        ctrl.linkedNoteCancelOnDocumentChange();
        ctrl.linkLoadEntries();
    }

    function addLink(pageId, xref, targetDoc, x) {
        return ctrl.linkAddEntryFromPending({
            sourceDocId: ctrl.document.id,
            targetDocId: targetDoc, targetPageKey: "tp-1", targetDocName: "Target " + targetDoc,
            sourcePage: 0, sourcePageId: pageId,
            sourceAnchor: { x: x, y: 0.2, w: 0.12, h: 0.06, space: "page" }
        }, xref);
    }

    function createLinkedNote() {
        ctrl.tocCreateLinkedNotebook({ x: 0.15, y: 0.25, w: 0.12, h: 0.06, space: "page" });
    }

    function dismissErrorChip() {
        if (ctrl.linkStorageError) ctrl.linkClearStorageError();
        else ctrl.linkClearCreateError();
    }

    function entryCount() { return Object.keys(ctrl.linkEntries || {}).length; }
    function markerCount() { return (ctrl.currentPageLinkMarkers || []).length; }
    function errorText() { return ctrl.linkStorageError || ""; }
    function createErrorText() { return ctrl.linkCreateError || ""; }
    function chipText() { return linkStorageErrorText || ""; }
    function errorChipVisible() { return linkStorageErrorChip.visible; }
    function toastCount() { return toasts.length; }
    function lastToast() { return toasts.length > 0 ? toasts[toasts.length - 1] : ""; }
    function clearToasts() { toasts = []; }
    function tocXrefCount() { return tocCrossDocEntries.length; }
    function lastTocXref() { return tocCrossDocEntries.length > 0 ? tocCrossDocEntries[tocCrossDocEntries.length - 1] : ({}); }
    function navCount() { return navigations.length; }
    function lastNav() { return navigations.length > 0 ? navigations[navigations.length - 1] : ({}); }
    function isCreatingLinkedNote() { return !!ctrl._creatingLinkedNotebook; }
    function createOpPhase() { return ctrl._linkedNoteCreateOp ? String(ctrl._linkedNoteCreateOp.phase || "") : ""; }
    function createTimerRunning() {
        for (var i = 0; i < ctrl.resources.length; ++i) {
            if (ctrl.resources[i] && ctrl.resources[i].running !== undefined && ctrl.resources[i].repeat === false && ctrl.resources[i].running) {
                return true;
            }
        }
        return false;
    }
    function isIdle(docId) {
        var s = ctrl._linkStates[docId];
        return !s || (s.status !== "loading" && !s.writing && s.pendingEdits.length === 0);
    }
    function docStatus(docId) { var s = ctrl._linkStates[docId]; return s ? s.status : "none"; }
    function docLoadToken(docId) { var s = ctrl._linkStates[docId]; return s ? s.loadToken : 0; }
    function docWriteToken(docId) { var s = ctrl._linkStates[docId]; return s ? s.writeToken : 0; }
}
)QML"_s.arg(code.storageBody, code.controllerBody, code.errorChipBody);

        QQmlComponent comp(&m_engine);
        comp.setData(qml.toUtf8(), QUrl(u"doc-links-harness.qml"_s));
        if (comp.isError()) {
            for (const auto &e : comp.errors()) std::cerr << "QML ERR: " << e.toString().toStdString() << "\n";
            return;
        }
        m_root.reset(comp.create());
        if (!m_root) return;
        for (QObject *child : m_root->children()) {
            if (child->property("linkFilePath").isValid()) {
                child->setProperty("linkFilePath", u"file://"_s + xochitlRoot + u"/%1/links.rm"_s);
                child->setProperty("linkJournalPath", u"file://"_s + journalPath);
                m_storage = child;
            } else if (child->property("linkEntries").isValid()) {
                child->setProperty("linkedNoteXochitlDir", u"file://"_s + xochitlRoot);
                m_ctrl = child;
            }
        }
    }

    bool valid() const { return m_root && m_storage && m_ctrl; }
    QObject *ctrl() const { return m_ctrl; }

    template <typename T>
    T call(const char *method) const
    {
        QVariant ret;
        QMetaObject::invokeMethod(m_root.get(), method, Q_RETURN_ARG(QVariant, ret));
        return ret.value<T>();
    }

    void invoke(const char *method) const
    {
        QMetaObject::invokeMethod(m_root.get(), method);
    }

    template <typename T>
    T call(const char *method, const QVariant &a1) const
    {
        QVariant ret;
        QMetaObject::invokeMethod(m_root.get(), method, Q_RETURN_ARG(QVariant, ret), Q_ARG(QVariant, a1));
        return ret.value<T>();
    }

    void openDoc(const QString &docId, const QStringList &pages = { u"p1"_s }, bool incomplete = false)
    {
        QVariantList plist;
        for (const auto &p : pages) plist.append(p);
        QMetaObject::invokeMethod(m_root.get(), "openDoc", Q_ARG(QVariant, docId), Q_ARG(QVariant, plist), Q_ARG(QVariant, incomplete));
    }

    QString addLink(const QString &pageId, const QString &xref, const QString &targetDoc, double x = 0.1)
    {
        QVariant ret;
        QMetaObject::invokeMethod(m_root.get(), "addLink", Q_RETURN_ARG(QVariant, ret),
            Q_ARG(QVariant, pageId), Q_ARG(QVariant, xref), Q_ARG(QVariant, targetDoc), Q_ARG(QVariant, x));
        return ret.toString();
    }

private:
    FaultNAMFactory m_factory;
    QQmlEngine m_engine;
    std::unique_ptr<QObject> m_root;
    QObject *m_storage = nullptr;
    QObject *m_ctrl = nullptr;
};

class NativeSceneItem : public QQuickItem {
    Q_OBJECT
    Q_PROPERTY(int nativePressCount READ nativePressCount NOTIFY nativeCountsChanged)
    Q_PROPERTY(int nativeMoveCount READ nativeMoveCount NOTIFY nativeCountsChanged)
    Q_PROPERTY(int nativeReleaseCount READ nativeReleaseCount NOTIFY nativeCountsChanged)
    Q_PROPERTY(int nativeCancelCount READ nativeCancelCount NOTIFY nativeCountsChanged)
public:
    explicit NativeSceneItem(QQuickItem *parent = nullptr) : QQuickItem(parent)
    {
        setAcceptedMouseButtons(Qt::AllButtons);
        setAcceptTouchEvents(true);
    }

    Q_INVOKABLE qreal projectX(qreal x) { ++projectionReads; return x - m_offset; }
    int projectionReads = 0;
    Q_INVOKABLE void panBy(qreal dx)
    {
        m_offset -= dx;
        if (window()) window()->update();
    }

    int nativePressCount() const { return m_presses; }
    int nativeMoveCount() const { return m_moves; }
    int nativeReleaseCount() const { return m_releases; }
    int nativeCancelCount() const { return m_cancels; }

    Q_INVOKABLE void resetNativeCounts()
    {
        m_presses = m_moves = m_releases = m_cancels = 0;
        emit nativeCountsChanged();
    }

signals:
    void nativeCountsChanged();
    void nativePointerDragged(qreal dx, qreal dy);

protected:
    void mousePressEvent(QMouseEvent *e) override
    {
        m_lastPos = e->position();
        ++m_presses;
        emit nativeCountsChanged();
        e->accept();
    }
    void mouseMoveEvent(QMouseEvent *e) override
    {
        const QPointF delta = e->position() - m_lastPos;
        m_lastPos = e->position();
        ++m_moves;
        emit nativeCountsChanged();
        emit nativePointerDragged(delta.x(), delta.y());
        e->accept();
    }
    void mouseReleaseEvent(QMouseEvent *e) override
    {
        ++m_releases;
        emit nativeCountsChanged();
        e->accept();
    }
    void touchEvent(QTouchEvent *e) override
    {
        if (e->type() == QEvent::TouchBegin && !e->points().isEmpty()) {
            m_lastPos = e->points().first().position();
            ++m_presses;
            emit nativeCountsChanged();
        } else if (e->type() == QEvent::TouchUpdate && !e->points().isEmpty()) {
            const QPointF pos = e->points().first().position();
            const QPointF delta = pos - m_lastPos;
            m_lastPos = pos;
            ++m_moves;
            emit nativeCountsChanged();
            emit nativePointerDragged(delta.x(), delta.y());
        } else if (e->type() == QEvent::TouchEnd) {
            ++m_releases;
            emit nativeCountsChanged();
        } else if (e->type() == QEvent::TouchCancel) {
            ++m_cancels;
            emit nativeCountsChanged();
        }
        e->accept();
    }

private:
    QPointF m_lastPos;
    qreal m_offset = 0;
    int m_presses = 0;
    int m_moves = 0;
    int m_releases = 0;
    int m_cancels = 0;
};

class SceneSession {
public:
    SceneSession(const ExtractedQml &code, const QString &xochitlRoot, const QString &journalPath,
                 FaultController *faults, bool cppNativeHost = false)
        : m_factory(faults)
    {
        m_view.engine()->setNetworkAccessManagerFactory(&m_factory);
        m_view.resize(800, 1000);

        const QString sceneType = cppNativeHost ? u"NativeSceneItem"_s : u"Item"_s;
        const QString nativeChild = cppNativeHost ? QString() : uR"QML(
            MouseArea {
                id: nativeMouseArea
                anchors.fill: parent
                z: 0
                property real lastX: 0
                property real lastY: 0
                onPressed: function (mouse) {
                    lastX = mouse.x;
                    lastY = mouse.y;
                    sceneRoot.maPresses += 1;
                    mouse.accepted = true;
                }
                onPositionChanged: function (mouse) {
                    var dx = mouse.x - lastX;
                    var dy = mouse.y - lastY;
                    lastX = mouse.x;
                    lastY = mouse.y;
                    sceneRoot.maMoves += 1;
                    sceneRoot.applyNativeDrag(dx, dy);
                }
                onReleased: function () {
                    sceneRoot.maReleases += 1;
                    if (sceneRoot.releaseSnapDx !== 0 || sceneRoot.releaseSnapDy !== 0) {
                        sceneRoot.applyNativeDrag(sceneRoot.releaseSnapDx, sceneRoot.releaseSnapDy);
                        sceneRoot.releaseSnapDx = 0;
                        sceneRoot.releaseSnapDy = 0;
                    }
                }
                onCanceled: function () {
                    sceneRoot.maCancels += 1;
                }
            }
        )QML"_s;

        const QString cppSignalWire = cppNativeHost ? uR"QML(
            onNativePointerDragged: function (dx, dy) { applyNativeDrag(dx, dy); }
        )QML"_s : QString();

        const QString qml = uR"QML(
import QtQml
import QtQuick
import QtCore 6.5
import DocLinksTest 1.0

Item {
    id: host
    width: 800; height: 1000
    property bool documentLoaded: true
    property var notePage: ({ id: "p1" })
    property var lastCrossDocAnchor: null
    property int selectionGetItemsCalls: 0
    property int selectionGetBoundsCalls: 0
    property int selectionFinishCalls: 0
    property int navigateCalls: 0
    property string lastNavigatedTargetDoc: ""
    function notifyToast() {}

    QtObject {
        id: navStub
        property var crossDocTocSelection: null
    }

    Item { id: storage; %1 }

    Item {
        id: ctrl
        property var document: null
        property int currentPage: 0
        property string currentPageId: ""
        property var activeLinkBackTarget: null
        property int activeLinkBackDepth: 0
        function tocNavigateToCrossDoc(xrefKey, targetDocId, targetPageKey) {
            host.navigateCalls += 1;
            host.lastNavigatedTargetDoc = String(targetDocId || "");
        }
        function tocAddCrossDocEntry() { return "xref:scene-1"; }
        function tocNavigateBackFromLinkedDoc() {}
        function tocStartCrossDocSelection(anchor) { host.lastCrossDocAnchor = anchor; }
        %2
    }

    QtObject {
        id: selectionApi
        readonly property string selectionLayer: "selection"
        property var currentItems: []
        property var currentBounds: null
        function getItems(layer, activeLayer) {
            host.selectionGetItemsCalls += 1;
            return currentItems;
        }
        function getItemBoundingRect(items) {
            host.selectionGetBoundsCalls += 1;
            return currentBounds;
        }
    }

    Loader {
        id: sceneLoader
        anchors.fill: parent
        sourceComponent: Component {
            %3 {
                id: sceneRoot
                anchors.fill: parent
                property string activeLayer: "layer-1"
                property real contentX: 0
                property real contentY: 0
                property real zoom: 1.0
                NativeSceneItem { id: viewportTransform; objectName: "nativeTransform" }
                property real silentPanY: 0
                property bool dragMovesSelection: true
                property bool dragSilentPan: false
                property real releaseSnapDx: 0
                property real releaseSnapDy: 0
                property int maPresses: 0
                property int maMoves: 0
                property int maReleases: 0
                property int maCancels: 0
                readonly property bool linkBackGestureAvailable: false
                readonly property string linkBackChipText: ""
                function navigateBackFromLinkedDoc() {}

                property QtObject controller: QtObject {
                    property rect paperNoteBounds: Qt.rect(0, 0, 1000, 1200)
                    property rect boundingRect: Qt.rect(0, 0, 1000, 1200)
                }

                function sceneToView(pt) {
                    var sx = (Number(pt.x) * (width / 1000.0)) * zoom - contentX;
                    var sy = (Number(pt.y) * (height / 1200.0)) * zoom - contentY - silentPanY;
                    return Qt.point(viewportTransform.projectX(sx), sy);
                }

                function applyNativeDrag(dx, dy) {
                    if (dragSilentPan) {
                        viewportTransform.panBy(dx);
                        silentPanY -= dy;
                        return;
                    }
                    if (!dragMovesSelection || !selectionApi.currentBounds) return;
                    var b = selectionApi.currentBounds;
                    var sceneDx = (dx / zoom) * (1000.0 / width);
                    var sceneDy = (dy / zoom) * (1200.0 / height);
                    selectionApi.currentBounds = Qt.rect(b.x + sceneDx, b.y + sceneDy, b.width, b.height);
                }

                function runSelectionAction(fn) { fn(); }
                function finishSelectionAction() { host.selectionFinishCalls += 1; }

                %4
                %5
                %6
                %7

                Item {
                    id: selectionPopout
                    signal linkToDocument()
                    signal createLinkedNote()
                    %8
                }

                function triggerPopoutLink() { selectionPopout.linkToDocument(); }
                function markerCount() { return sourceDocumentLinkMarkers.count; }
                function markerX(i) { var it = sourceDocumentLinkMarkers.itemAt(i); return it ? it.x : -1; }
                function markerY(i) { var it = sourceDocumentLinkMarkers.itemAt(i); return it ? it.y : -1; }
                function markerVisible(i) { var it = sourceDocumentLinkMarkers.itemAt(i); return it ? !!it.visible : false; }
            }
        }
    }

    function sceneItem() { return sceneLoader.item; }

    function openDoc(docId, pages) {
        ctrl.currentPage = 0;
        ctrl.currentPageId = (pages && pages.length > 0) ? pages[0] : "";
        ctrl.document = docId ? {
            id: docId, pages: pages || [],
            pageForId: function(pid) { return this.pages.indexOf(pid); },
            idForPage: function(i) { return (i >= 0 && i < this.pages.length) ? this.pages[i] : ""; }
        } : null;
        ctrl.linkLoadEntries();
    }

    function switchPage(pageIndex, pageId) {
        ctrl.currentPage = pageIndex;
        ctrl.currentPageId = pageId;
    }

    function addLink(pageId, xref, targetDoc, x, y, w, h) {
        return ctrl.linkAddEntryFromPending({
            sourceDocId: ctrl.document.id,
            targetDocId: targetDoc, targetPageKey: "tp-1", targetDocName: "Target " + targetDoc,
            sourcePage: ctrl.currentPage, sourcePageId: pageId,
            sourceAnchor: { x: x, y: y, w: w, h: h, space: "page" }
        }, xref);
    }

    function setSelection(items, x, y, w, h) {
        selectionApi.currentItems = items || [];
        selectionApi.currentBounds = (items && items.length > 0) ? Qt.rect(x, y, w, h) : null;
    }

    function clearSelection() {
        selectionApi.currentItems = [];
        selectionApi.currentBounds = null;
    }

    function triggerPopoutLink() { sceneLoader.item.triggerPopoutLink(); }
    function markerCount() { return sceneLoader.item.markerCount(); }
    function markerX(i) { return sceneLoader.item.markerX(i); }
    function markerY(i) { return sceneLoader.item.markerY(i); }
    function markerVisible(i) { return sceneLoader.item.markerVisible(i); }
    function viewportRevision() { return sceneLoader.item.linkMarkerViewportRevision; }
    function docStatus(docId) { var s = ctrl._linkStates[docId]; return s ? s.status : "none"; }
    function isIdle(docId) {
        var s = ctrl._linkStates[docId];
        return !s || (s.status !== "loading" && !s.writing && s.pendingEdits.length === 0);
    }
    function resetSelectionCounters() {
        selectionGetItemsCalls = 0;
        selectionGetBoundsCalls = 0;
    }
    function setPan(cx, cy) {
        sceneLoader.item.contentX = cx;
        sceneLoader.item.contentY = cy;
    }
    function setZoom(z) {
        sceneLoader.item.zoom = z;
    }
    function setSilentPanMode(enabled) {
        sceneLoader.item.dragSilentPan = !!enabled;
        sceneLoader.item.dragMovesSelection = !enabled;
    }
    function setDocumentLoaded(loaded) {
        documentLoaded = !!loaded;
    }
}
)QML"_s.arg(code.storageBody, code.controllerBody, sceneType, nativeChild, cppSignalWire,
            code.sceneMarkersBody, code.sceneSelectionBody, code.popoutBody);

        QQmlComponent comp(m_view.engine());
        comp.setData(qml.toUtf8(), QUrl(u"doc-links-scene-harness.qml"_s));
        if (comp.isError()) {
            for (const auto &e : comp.errors()) std::cerr << "SCENE QML ERR: " << e.toString().toStdString() << "\n";
            return;
        }
        m_root.reset(qobject_cast<QQuickItem *>(comp.create()));
        if (!m_root) return;
        m_root->setParentItem(m_view.contentItem());
        m_view.show();
        pump();

        for (QObject *child : m_root->children()) {
            if (child->property("linkFilePath").isValid()) {
                child->setProperty("linkFilePath", u"file://"_s + xochitlRoot + u"/%1/links.rm"_s);
                child->setProperty("linkJournalPath", u"file://"_s + journalPath);
                m_storage = child;
            } else if (child->property("linkEntries").isValid()) {
                m_ctrl = child;
            }
        }
        QVariant sceneVar;
        QMetaObject::invokeMethod(m_root.get(), "sceneItem", Q_RETURN_ARG(QVariant, sceneVar));
        m_scene = qobject_cast<QQuickItem *>(sceneVar.value<QObject *>());
    }

    ~SceneSession()
    {
        m_root.reset();
    }

    bool valid() const { return m_root && m_storage && m_ctrl && m_scene; }
    QQuickView &view() { return m_view; }
    QQuickItem *root() const { return m_root.get(); }
    QQuickItem *scene() const { return m_scene; }
    QObject *ctrl() const { return m_ctrl; }

    template <typename T>
    T call(const char *method) const
    {
        QVariant ret;
        QMetaObject::invokeMethod(m_root.get(), method, Q_RETURN_ARG(QVariant, ret));
        return ret.value<T>();
    }

    void invoke(const char *method) const
    {
        QMetaObject::invokeMethod(m_root.get(), method);
    }

    template <typename T>
    T call(const char *method, const QVariant &a1) const
    {
        QVariant ret;
        QMetaObject::invokeMethod(m_root.get(), method, Q_RETURN_ARG(QVariant, ret), Q_ARG(QVariant, a1));
        return ret.value<T>();
    }

    void openDoc(const QString &docId, const QStringList &pages = { u"p1"_s })
    {
        QVariantList plist;
        for (const auto &p : pages) plist.append(p);
        QMetaObject::invokeMethod(m_root.get(), "openDoc", Q_ARG(QVariant, docId), Q_ARG(QVariant, plist));
    }

    void switchPage(int pageIndex, const QString &pageId)
    {
        QMetaObject::invokeMethod(m_root.get(), "switchPage", Q_ARG(QVariant, pageIndex), Q_ARG(QVariant, pageId));
    }

    QString addLink(const QString &pageId, const QString &xref, const QString &targetDoc,
                    double x, double y, double w, double h)
    {
        QVariant ret;
        QMetaObject::invokeMethod(m_root.get(), "addLink", Q_RETURN_ARG(QVariant, ret),
            Q_ARG(QVariant, pageId), Q_ARG(QVariant, xref), Q_ARG(QVariant, targetDoc),
            Q_ARG(QVariant, x), Q_ARG(QVariant, y), Q_ARG(QVariant, w), Q_ARG(QVariant, h));
        return ret.toString();
    }

    void setSelection(const QVariantList &items, double x, double y, double w, double h)
    {
        QMetaObject::invokeMethod(m_root.get(), "setSelection",
            Q_ARG(QVariant, items), Q_ARG(QVariant, x), Q_ARG(QVariant, y), Q_ARG(QVariant, w), Q_ARG(QVariant, h));
    }

    void clearSelection() { QMetaObject::invokeMethod(m_root.get(), "clearSelection"); }
    void resetSelectionCounters() { QMetaObject::invokeMethod(m_root.get(), "resetSelectionCounters"); }
    void setPan(double cx, double cy) { QMetaObject::invokeMethod(m_root.get(), "setPan", Q_ARG(QVariant, cx), Q_ARG(QVariant, cy)); }
    void setZoom(double z) { QMetaObject::invokeMethod(m_root.get(), "setZoom", Q_ARG(QVariant, z)); }
    void setSilentPanMode(bool en) { QMetaObject::invokeMethod(m_root.get(), "setSilentPanMode", Q_ARG(QVariant, en)); }
    void setDocumentLoaded(bool loaded) { QMetaObject::invokeMethod(m_root.get(), "setDocumentLoaded", Q_ARG(QVariant, loaded)); }

    void mousePress(QPointF pt)
    {
        QWindowSystemInterface::handleMouseEvent(&m_view, pt, m_view.mapToGlobal(pt), Qt::LeftButton, Qt::LeftButton, QEvent::MouseButtonPress);
        QCoreApplication::processEvents();
    }
    void mouseMove(QPointF pt)
    {
        QWindowSystemInterface::handleMouseEvent(&m_view, pt, m_view.mapToGlobal(pt), Qt::LeftButton, Qt::NoButton, QEvent::MouseMove);
        QCoreApplication::processEvents();
    }
    void mouseRelease(QPointF pt)
    {
        QWindowSystemInterface::handleMouseEvent(&m_view, pt, m_view.mapToGlobal(pt), Qt::NoButton, Qt::LeftButton, QEvent::MouseButtonRelease);
        QCoreApplication::processEvents();
    }

    QWindowSystemInterface::TouchPoint touchPoint(int id, QPointF pt, QEventPoint::State state)
    {
        QWindowSystemInterface::TouchPoint p;
        p.id = id;
        p.area = QRectF(m_view.mapToGlobal(pt), QSizeF(1, 1));
        p.state = state;
        return p;
    }
    void touch(QPointingDevice *dev, const QList<QWindowSystemInterface::TouchPoint> &points)
    {
        QWindowSystemInterface::handleTouchEvent(&m_view, dev, points);
        QCoreApplication::processEvents();
    }
    void touchPress(QPointingDevice *dev, int id, QPointF pt)
    {
        touch(dev, { touchPoint(id, pt, QEventPoint::State::Pressed) });
    }
    void touchMove(QPointingDevice *dev, int id, QPointF pt)
    {
        touch(dev, { touchPoint(id, pt, QEventPoint::State::Updated) });
    }
    void touchRelease(QPointingDevice *dev, int id, QPointF pt)
    {
        touch(dev, { touchPoint(id, pt, QEventPoint::State::Released) });
    }
    void touchCancel(QPointingDevice *dev)
    {
        QWindowSystemInterface::handleTouchCancelEvent(&m_view, dev);
        QCoreApplication::processEvents();
    }

    void stylusDrag(QPointingDevice *dev, QPointF from, QPointF to, std::function<void()> onMove = {})
    {
        QWindowSystemInterface::handleTabletEvent(&m_view, dev, from, m_view.mapToGlobal(from), Qt::LeftButton, 0.6, 0, 0, 0, 0, 0);
        QCoreApplication::processEvents();
        if (onMove) onMove();
        QWindowSystemInterface::handleTabletEvent(&m_view, dev, to, m_view.mapToGlobal(to), Qt::LeftButton, 0.6, 0, 0, 0, 0, 0);
        QCoreApplication::processEvents();
        QWindowSystemInterface::handleTabletEvent(&m_view, dev, to, m_view.mapToGlobal(to), Qt::NoButton, 0.0, 0, 0, 0, 0, 0);
        QCoreApplication::processEvents();
    }

private:
    FaultNAMFactory m_factory;
    QQuickView m_view;
    std::unique_ptr<QQuickItem> m_root;
    QObject *m_storage = nullptr;
    QObject *m_ctrl = nullptr;
    QQuickItem *m_scene = nullptr;
};

struct FakeLibrarian {
    QString xochitlDir;
    bool absent = false;
    bool uninitialized = false;
    bool missingRename = false;
    QString renameProbeReply;
    bool unexpectedProbe = false;
    bool createReturnsDirectUuid = false;
    bool lostCreateReply = false;
    QString createRejectReply;
    bool lookupNeverFinds = false;
    bool lookupAmbiguous = false;
    QString lookupErrorReply;
    QString forcedLookupUuid;
    int lookupDelayPolls = 0;
    QString renameRejectReply;
    bool renameSilentFail = false;
    int createDelayMs = 20;
    int renameDelayMs = 20;
    int contentDelayMs = 0;
    bool contentUseLegacyPages = false;
    bool contentWithDeletedFirstPage = false;
    bool contentAllDeletedWithLegacy = false;
    bool omitTargetParent = false;
    enum TamperCreated {
        NoTamperCreated,
        TamperWrongName,
        TamperWrongParent,
        TamperCollectionType,
        TamperDeleted,
        TamperStaleTime
    } tamperCreated = NoTamperCreated;
    bool tamperFinalWrongName = false;

    int createCalls = 0;
    int lookupCalls = 0;
    int renameCalls = 0;
    int totalSignalCalls = 0;
    QString lastTempTitle;
    QString lastParentArg;
    QString lastRenameArg;
    QStringList createdUuids;
    int lookupMissesRemaining = 0;

    void reset(const QString &dir)
    {
        *this = FakeLibrarian{};
        xochitlDir = dir;
    }

    static bool isLowerUuid(const QString &s)
    {
        static const QRegularExpression re(
            u"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"_s);
        return re.match(s).hasMatch();
    }

    static qsizetype findArgSeparator(const QString &params)
    {
        if (params.size() > 36 && params.at(36) == QLatin1Char(',') && isLowerUuid(params.left(36))) {
            return 36;
        }
        return params.lastIndexOf(QLatin1Char(','));
    }

    static QString freshUuid()
    {
        return QUuid::createUuid().toString(QUuid::WithoutBraces).toLower();
    }

    void writeCreatedFiles(const QString &uuid, const QString &name, const QString &parentId)
    {
        QString storedName = name;
        QString storedParent = parentId;
        QString storedType = u"DocumentType"_s;
        bool storedDeleted = false;
        qint64 ts = QDateTime::currentMSecsSinceEpoch();
        if (tamperCreated == TamperWrongName) storedName = u"Wrong notebook"_s;
        else if (tamperCreated == TamperWrongParent) storedParent = freshUuid();
        else if (tamperCreated == TamperCollectionType) storedType = u"CollectionType"_s;
        else if (tamperCreated == TamperDeleted) storedDeleted = true;
        else if (tamperCreated == TamperStaleTime) ts -= 300000;

        QJsonObject meta{
            { u"deleted"_s, storedDeleted },
            { u"createdTime"_s, QString::number(ts) },
            { u"lastModified"_s, QString::number(ts) },
            { u"parent"_s, storedParent },
            { u"type"_s, storedType },
            { u"visibleName"_s, storedName }
        };
        if (omitTargetParent) meta.remove(u"parent"_s);
        writeRaw(xochitlDir + u"/"_s + uuid + u".metadata"_s, QJsonDocument(meta).toJson(QJsonDocument::Compact));

        if (contentDelayMs >= 0) {
            const bool legacy = contentUseLegacyPages;
            const bool withDel = contentWithDeletedFirstPage;
            const bool allDelLegacy = contentAllDeletedWithLegacy;
            const QString contentPath = xochitlDir + u"/"_s + uuid + u".content"_s;
            auto writeContent = [contentPath, legacy, withDel, allDelLegacy]() {
                QJsonObject content;
                if (allDelLegacy) {
                    const QJsonObject deadPage{
                        { u"id"_s, u"dead"_s },
                        { u"deleted"_s, QJsonObject{ { u"value"_s, 1 } } }
                    };
                    content.insert(u"cPages"_s, QJsonObject{ { u"pages"_s, QJsonArray{ deadPage } } });
                    content.insert(u"pages"_s, QJsonArray{ u"dead"_s });
                } else if (legacy) {
                    content.insert(u"pages"_s, QJsonArray{ u"legacy-page-1"_s, u"legacy-page-2"_s });
                } else if (withDel) {
                    const QJsonObject delPage{
                        { u"id"_s, u"deleted-page-0"_s },
                        { u"idx"_s, QJsonObject{ { u"value"_s, u"aa"_s } } },
                        { u"deleted"_s, QJsonObject{ { u"value"_s, 1 } } }
                    };
                    const QJsonObject secondPage{
                        { u"id"_s, u"live-page-second"_s },
                        { u"idx"_s, QJsonObject{ { u"value"_s, u"bb"_s } } }
                    };
                    const QJsonObject firstPage{
                        { u"id"_s, u"live-page-first"_s },
                        { u"idx"_s, QJsonObject{ { u"value"_s, u"ba"_s } } }
                    };
                    content.insert(u"cPages"_s, QJsonObject{
                        { u"pages"_s, QJsonArray{ delPage, secondPage, firstPage } }
                    });
                } else {
                    const QJsonObject firstPage{
                        { u"id"_s, u"page-alpha"_s },
                        { u"idx"_s, QJsonObject{ { u"value"_s, u"ba"_s } } }
                    };
                    content.insert(u"cPages"_s, QJsonObject{
                        { u"pages"_s, QJsonArray{ firstPage } }
                    });
                }
                writeRaw(contentPath, QJsonDocument(content).toJson(QJsonDocument::Compact));
            };
            if (contentDelayMs == 0) writeContent();
            else QTimer::singleShot(contentDelayMs, qApp, writeContent);
        }
    }

    QString handleSignal(const QString &signal, const QString &param)
    {
        ++totalSignalCalls;
        if (absent) return {};

        if (signal == u"lookupEntry"_s) {
            if (param.isEmpty()) return u"ERROR: empty input"_s;
            ++lookupCalls;
            if (!lookupErrorReply.isEmpty()) return lookupErrorReply;
            if (lookupNeverFinds) return u"ERROR: not found: "_s + param;
            if (lookupAmbiguous) return freshUuid() + u"\n"_s + freshUuid();
            if (!forcedLookupUuid.isEmpty()) return forcedLookupUuid;
            if (lookupMissesRemaining > 0) {
                --lookupMissesRemaining;
                return u"ERROR: not found: "_s + param;
            }
            QStringList matches;
            QDir dir(xochitlDir);
            const QStringList files = dir.entryList({ u"*.metadata"_s }, QDir::Files);
            for (const QString &fn : files) {
                const QJsonDocument doc = QJsonDocument::fromJson(readRaw(dir.filePath(fn)));
                if (!doc.isObject()) continue;
                const QJsonObject obj = doc.object();
                if (obj.value(u"deleted"_s).toBool()) continue;
                if (obj.value(u"parent"_s).toString() == u"trash"_s) continue;
                if (obj.value(u"visibleName"_s).toString() == param) {
                    matches.append(fn.left(fn.size() - 9));
                }
            }
            if (matches.isEmpty()) return u"ERROR: not found: "_s + param;
            return matches.join(u"\n"_s);
        }

        if (signal == u"createNotebook"_s) {
            if (uninitialized) return u"ERROR: extension not initialized"_s;
            if (param.isEmpty()) return unexpectedProbe ? u"ok"_s : u"ERROR: name is empty"_s;
            ++createCalls;
            if (!createRejectReply.isEmpty()) return createRejectReply;

            QString name = param;
            QString parentId;
            const qsizetype comma = findArgSeparator(param);
            if (comma >= 0) {
                const QString rhs = param.mid(comma + 1).trimmed();
                if (isLowerUuid(rhs)) {
                    name = param.left(comma);
                    parentId = rhs;
                }
            }
            lastTempTitle = name;
            lastParentArg = parentId;
            const QString uuid = freshUuid();
            createdUuids.append(uuid);
            lookupMissesRemaining = lookupDelayPolls;

            auto performCreate = [this, uuid, name, parentId]() {
                writeCreatedFiles(uuid, name, parentId);
            };
            if (createDelayMs <= 0) performCreate();
            else QTimer::singleShot(createDelayMs, qApp, performCreate);

            if (lostCreateReply) return {};
            return createReturnsDirectUuid ? uuid : u"ok"_s;
        }

        if (signal == u"renameEntry"_s) {
            if (missingRename) return {};
            if (uninitialized) return u"ERROR: extension not initialized"_s;
            if (param.isEmpty()) return renameProbeReply.isEmpty() ? u"ERROR: expected: nameOrId,newName"_s : renameProbeReply;
            ++renameCalls;
            lastRenameArg = param;
            if (!renameRejectReply.isEmpty()) return renameRejectReply;

            const qsizetype comma = findArgSeparator(param);
            if (comma <= 0) return u"ERROR: expected: nameOrId,newName"_s;
            const QString targetId = param.left(comma).trimmed();
            const QString newName = param.mid(comma + 1);
            if (renameSilentFail) return u"ok"_s;

            const QString metaPath = xochitlDir + u"/"_s + targetId + u".metadata"_s;
            const QString finalName = tamperFinalWrongName ? u"Corrupted title"_s : newName;
            auto performRename = [metaPath, finalName]() {
                const QJsonDocument doc = QJsonDocument::fromJson(readRaw(metaPath));
                if (!doc.isObject()) return;
                QJsonObject obj = doc.object();
                obj.insert(u"visibleName"_s, finalName);
                obj.insert(u"lastModified"_s, QString::number(QDateTime::currentMSecsSinceEpoch()));
                writeRaw(metaPath, QJsonDocument(obj).toJson(QJsonDocument::Compact));
            };
            if (renameDelayMs <= 0) performRename();
            else QTimer::singleShot(renameDelayMs, qApp, performRename);
            return u"ok"_s;
        }

        return {};
    }
};

FakeLibrarian *gFakeLibrarian = nullptr;

class FakeXoviMessageBroker : public QObject {
    Q_OBJECT
    Q_PROPERTY(QVariantList listeningFor READ listeningFor WRITE setListeningFor NOTIFY listeningForChanged)
public:
    explicit FakeXoviMessageBroker(QObject *parent = nullptr) : QObject(parent) {}
    QVariantList listeningFor() const { return m_listeningFor; }
    void setListeningFor(const QVariantList &v) { m_listeningFor = v; emit listeningForChanged(); }

    Q_INVOKABLE QString sendSimpleSignal(const QString &signal, const QString &param)
    {
        return gFakeLibrarian ? gFakeLibrarian->handleSignal(signal, param) : QString();
    }

signals:
    void listeningForChanged();

private:
    QVariantList m_listeningFor;
};

void writeSourceMetadata(const QString &xochitl, const QString &docId, const QString &parentId, const QString &visibleName = u"Source note"_s)
{
    const QJsonObject meta{
        { u"deleted"_s, false },
        { u"createdTime"_s, QString::number(QDateTime::currentMSecsSinceEpoch() - 10000) },
        { u"lastModified"_s, QString::number(QDateTime::currentMSecsSinceEpoch() - 5000) },
        { u"parent"_s, parentId },
        { u"type"_s, u"DocumentType"_s },
        { u"visibleName"_s, visibleName }
    };
    writeRaw(xochitl + u"/"_s + docId + u".metadata"_s, QJsonDocument(meta).toJson(QJsonDocument::Compact));
}

QJsonObject readJsonFile(const QString &path)
{
    const QJsonDocument doc = QJsonDocument::fromJson(readRaw(path));
    return doc.isObject() ? doc.object() : QJsonObject{};
}

}

int main(int argc, char **argv)
{
    qputenv("QT_QPA_PLATFORM", "offscreen");
    qputenv("QML_XHR_ALLOW_FILE_READ", "1");
    qputenv("QML_XHR_ALLOW_FILE_WRITE", "1");
    QGuiApplication app(argc, argv);
    app.setOrganizationName(u"doclinks-test"_s);
    app.setApplicationName(u"doclinks-test"_s);
    gPrevMsgHandler = qInstallMessageHandler(harnessMessageHandler);
    qmlRegisterType<NativeSceneItem>("DocLinksTest", 1, 0, "NativeSceneItem");

    if (argc < 4) return 2;
    const QString patchedQmlDir = QString::fromUtf8(argv[1]);
    const QString docLinksQmd = QString::fromUtf8(readRaw(QString::fromUtf8(argv[2])));
    const QString selectionQmd = QString::fromUtf8(readRaw(QString::fromUtf8(argv[3])));
    const ExtractedQml code = extractProductionQml(patchedQmlDir);
    if (!check(!code.storageBody.isEmpty() && !code.controllerBody.isEmpty() && !code.errorChipBody.isEmpty()
                   && !code.sceneMarkersBody.isEmpty() && !code.sceneSelectionBody.isEmpty() && !code.popoutBody.isEmpty(),
               "extract production QML from patched Values.qml, DocumentView.qml, and DeviceSceneView.qml"))
        return 1;

    check(!code.sceneMarkersBody.contains(u"repeat: true"_s)
              && !code.sceneSelectionBody.contains(u"Timer"_s) && !code.popoutBody.contains(u"Timer"_s)
              && !code.sceneSelectionBody.contains(u"console.log"_s) && !code.sceneMarkersBody.contains(u"console.log"_s),
          "static: no recurring marker/selection timers or hot-path logs in extracted QML");

    {
        const QRegularExpression syncXhrRe(uR"(open\s*\([^)]*,\s*false\s*\))"_s);
        check(!docLinksQmd.contains(u"IMPORT net.asivery.XoviMessageBroker"_s)
                  && !docLinksQmd.contains(u"desktopClipboard"_s)
                  && !syncXhrRe.match(docLinksQmd).hasMatch()
                  && !selectionQmd.contains(u"IMPORT net.asivery.XoviMessageBroker"_s),
              "static: docLinks.qmd has no static broker import, no native fallback, and no synchronous XHR");
    }

    QTemporaryDir tmp;
    if (!check(tmp.isValid(), "create temp dir")) return 1;
    const QString xochitl = tmp.path() + u"/xochitl"_s;
    const QString journal = tmp.path() + u"/state/links-journal.conf"_s;
    QDir().mkpath(xochitl);
    FaultController faults;

    {
        QDir().mkpath(xochitl + u"/doc-empty"_s);
        writeRaw(xochitl + u"/doc-unreadable/links.rm"_s, linksPayload({ { u"link:keep"_s, sampleLink(u"p1"_s, u"x1"_s, u"t1"_s) } }));
        ::chmod((xochitl + u"/doc-unreadable/links.rm"_s).toUtf8().constData(), 0000);
        writeRaw(xochitl + u"/doc-baddir/links.rm"_s, linksPayload({ { u"link:keep"_s, sampleLink(u"p1"_s, u"x1"_s, u"t1"_s) } }));
        ::chmod((xochitl + u"/doc-baddir"_s).toUtf8().constData(), 0000);

        Session s(code, xochitl, journal, &faults);
        if (check(s.valid(), "compile extracted production QML")) {
            s.openDoc(u"doc-empty"_s);
            bool ok = waitUntil([&]() { return s.call<QString>("docStatus", u"doc-empty"_s) == u"ready"_s; });
            ok = ok && s.call<int>("entryCount") == 0 && s.call<QString>("errorText").isEmpty();
            s.addLink(u"p1"_s, u"x1"_s, u"t1"_s, 0.2);
            ok = ok && waitUntil([&]() { return s.call<bool>("isIdle", u"doc-empty"_s); });
            ok = ok && parseLinksFile(xochitl + u"/doc-empty/links.rm"_s).size() == 1;
            check(ok, "storage: confirmed absent loads empty and persists links.rm format");

            s.openDoc(u"doc-nodir"_s);
            ok = waitUntil([&]() { return s.call<QString>("docStatus", u"doc-nodir"_s) == u"ready"_s; });
            check(ok && s.call<int>("entryCount") == 0 && s.call<QString>("errorText").isEmpty(),
                  "storage: missing doc dir in readable root confirmed absent");

            QMetaObject::invokeMethod(s.ctrl(), "linkRemoveEntriesForXref", Q_ARG(QVariant, "not-a-link"), Q_ARG(QVariant, "doc-nodir"));
            check(s.call<bool>("isIdle", "doc-nodir") && s.call<QString>("errorText").isEmpty(),
                  "deleting an unrelated bookmark does not write links.rm");

            s.openDoc(u"doc-unreadable"_s);
            ok = waitUntil([&]() { return s.call<QString>("docStatus", u"doc-unreadable"_s) == u"error"_s; });
            ok = ok && !s.call<QString>("errorText").isEmpty() && s.call<bool>("errorChipVisible");
            ok = ok && s.addLink(u"p1"_s, u"x2"_s, u"t2"_s, 0.3).isEmpty();
            ::chmod((xochitl + u"/doc-unreadable/links.rm"_s).toUtf8().constData(), 0644);
            ok = ok && parseLinksFile(xochitl + u"/doc-unreadable/links.rm"_s).contains(u"link:keep"_s);
            check(ok, "storage: unreadable links.rm fails closed and blocks overwrite");

            s.openDoc(u"doc-baddir"_s);
            ok = waitUntil([&]() { return s.call<QString>("docStatus", u"doc-baddir"_s) == u"error"_s; });
            ::chmod((xochitl + u"/doc-baddir"_s).toUtf8().constData(), 0755);
            check(ok && !s.call<QString>("errorText").isEmpty()
                      && parseLinksFile(xochitl + u"/doc-baddir/links.rm"_s).contains(u"link:keep"_s),
                  "storage: unreadable doc directory fails closed");
        }
    }

    {
        const QString docId = u"doc-ac1"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        writeRaw(path, linksPayload({
            { u"link:one"_s, sampleLink(u"p1"_s, u"xref:1"_s, u"t1"_s, 0.1) },
            { u"link:two"_s, sampleLink(u"p1"_s, u"xref:2"_s, u"t2"_s, 0.4) }
        }));

        faults.clear();
        faults.delay(QNetworkAccessManager::GetOperation, docId + u"/links.rm"_s);
        Session s(code, xochitl, journal, &faults);
        s.openDoc(docId, { u"p1"_s, u"p2"_s });
        bool ok = waitUntil([&]() { return !faults.held.empty(); });
        const QString k3 = s.addLink(u"p1"_s, u"xref:3"_s, u"t3"_s, 0.7);
        QVariantMap before{{"x", 0.7}, {"y", 0.2}, {"w", 0.12}, {"h", 0.06}, {"space", "page"}};
        QVariantMap after = before;
        after["x"] = 0.8;
        QVariant moved;
        QMetaObject::invokeMethod(s.ctrl(), "linkUpdateMovedSelectionAnchor", Q_RETURN_ARG(QVariant, moved),
            Q_ARG(QVariant, before), Q_ARG(QVariant, after));
        s.openDoc({});
        ok = ok && moved.toBool() && !k3.isEmpty() && s.call<int>("entryCount") == 0;
        ok = ok && faults.release(docId) && waitUntil([&]() { return s.call<bool>("isIdle", docId); });
        const QJsonObject disk = parseLinksFile(path);
        ok = ok && disk.size() == 3 && disk.contains(u"link:one"_s) && disk.contains(u"link:two"_s) && disk.value(k3).toObject().value("anchorX").toDouble() == 0.8;

        Session reopen(code, xochitl, journal, &faults);
        reopen.openDoc(docId, { u"p1"_s, u"p2"_s });
        ok = ok && waitUntil([&]() { return reopen.call<QString>("docStatus", docId) == u"ready"_s; });
        check(ok && reopen.call<int>("entryCount") == 3 && reopen.call<int>("markerCount") == 3,
              "AC1: delayed load + add 3rd + close before callback + reopen preserves all 3");

        faults.clear();
        faults.delay(QNetworkAccessManager::GetOperation, docId + u"/links.rm"_s);
        Session s3(code, xochitl, journal, &faults);
        s3.openDoc(docId, { u"p1"_s, u"p2"_s });
        ok = waitUntil([&]() { return !faults.held.empty(); });
        QVariantMap patch{ { u"anchorX"_s, 0.55 }, { u"targetDocName"_s, u"Renamed"_s } };
        QVariant uRet, rRet;
        QMetaObject::invokeMethod(s3.ctrl(), "linkUpdateEntry", Q_RETURN_ARG(QVariant, uRet),
            Q_ARG(QVariant, u"link:one"_s), Q_ARG(QVariant, patch), Q_ARG(QVariant, docId));
        QMetaObject::invokeMethod(s3.ctrl(), "linkRemoveEntriesForXref", Q_RETURN_ARG(QVariant, rRet),
            Q_ARG(QVariant, u"xref:2"_s), Q_ARG(QVariant, docId));
        ok = ok && uRet.toBool() && rRet.toBool() && faults.release(docId)
            && waitUntil([&]() { return s3.call<bool>("isIdle", docId); });
        const QJsonObject upd = parseLinksFile(path);
        ok = ok && upd.size() == 2 && !upd.contains(u"link:two"_s)
            && upd.value(u"link:one"_s).toObject().value(u"targetDocName"_s).toString() == u"Renamed"_s
            && qAbs(upd.value(u"link:one"_s).toObject().value(u"anchorX"_s).toDouble() - 0.55) < 0.001;

        QMetaObject::invokeMethod(s3.ctrl(), "linkRemoveEntry", Q_ARG(QVariant, u"link:one"_s), Q_ARG(QVariant, docId));
        QMetaObject::invokeMethod(s3.ctrl(), "linkRemoveEntry", Q_ARG(QVariant, k3), Q_ARG(QVariant, docId));
        ok = ok && waitUntil([&]() { return s3.call<bool>("isIdle", docId); });
        ok = ok && readRaw(path) == (kRmHeader + "[cleared:" + docId.toUtf8() + "]");
        Session s4(code, xochitl, journal, &faults);
        s4.openDoc(docId, { u"p1"_s });
        ok = ok && waitUntil([&]() { return s4.call<QString>("docStatus", docId) == u"ready"_s; });
        check(ok && s4.call<int>("entryCount") == 0, "AC1: ordered updates, deletions, and cleared format survive reopen");
    }

    {
        const QString docA = u"doc-two-a"_s, docB = u"doc-two-b"_s;
        writeRaw(xochitl + u"/"_s + docA + u"/links.rm"_s, linksPayload({
            { u"link:a1"_s, sampleLink(u"pa1"_s, u"xa1"_s, u"t1"_s, 0.1) },
            { u"link:a2"_s, sampleLink(u"pa1"_s, u"xa2"_s, u"t2"_s, 0.3) }
        }));
        writeRaw(xochitl + u"/"_s + docB + u"/links.rm"_s, linksPayload({
            { u"link:b1"_s, sampleLink(u"pb1"_s, u"xb1"_s, u"t3"_s, 0.2) }
        }));
        faults.clear();
        faults.delay(QNetworkAccessManager::GetOperation, docA + u"/links.rm"_s);
        faults.delay(QNetworkAccessManager::GetOperation, docB + u"/links.rm"_s);
        Session s(code, xochitl, journal, &faults);
        s.openDoc(docA, { u"pa1"_s });
        bool ok = waitUntil([&]() { return faults.held.size() == 1; });
        const QString ka3 = s.addLink(u"pa1"_s, u"xa3"_s, u"t4"_s, 0.6);
        s.openDoc(docB, { u"pb1"_s });
        ok = ok && waitUntil([&]() { return faults.held.size() == 2; });
        const QString kb2 = s.addLink(u"pb1"_s, u"xb2"_s, u"t5"_s, 0.5);
        ok = ok && faults.release(docA) && waitUntil([&]() { return s.call<bool>("isIdle", docA); });
        ok = ok && s.call<int>("entryCount") == 1;
        ok = ok && faults.release(docB) && waitUntil([&]() { return s.call<bool>("isIdle", docB); });
        const QJsonObject diskA = parseLinksFile(xochitl + u"/"_s + docA + u"/links.rm"_s);
        const QJsonObject diskB = parseLinksFile(xochitl + u"/"_s + docB + u"/links.rm"_s);
        check(ok && diskA.size() == 3 && diskA.contains(ka3) && !diskA.contains(kb2)
                  && diskB.size() == 2 && diskB.contains(kb2) && !diskB.contains(ka3)
                  && s.call<int>("entryCount") == 2,
              "AC1: two documents isolate delayed loads, pending edits, and persistence");
    }

    {
        const QString docId = u"doc-ac2"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        writeRaw(path, linksPayload({
            { u"link:k1"_s, sampleLink(u"p1"_s, u"x1"_s, u"t1"_s, 0.1) },
            { u"link:k2"_s, sampleLink(u"p2"_s, u"x2"_s, u"t2"_s, 0.4) }
        }));
        faults.clear();
        Session s(code, xochitl, journal, &faults);
        s.openDoc(docId, { u"p1"_s, u"p2"_s }, true);
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
        const int loadTok = s.call<int>("docLoadToken", docId);
        QMetaObject::invokeMethod(s.ctrl(), "linkRevalidateEntries");
        pump();
        ok = ok && s.call<int>("entryCount") == 2 && parseLinksFile(path).size() == 2;

        QVariantMap fakeEmpty{ { u"ok"_s, true }, { u"entries"_s, QVariantMap() }, { u"raw"_s, u""_s } };
        QMetaObject::invokeMethod(s.ctrl(), "linkHandleReadResult", Q_ARG(QVariant, docId), Q_ARG(QVariant, loadTok), Q_ARG(QVariant, fakeEmpty));
        QMetaObject::invokeMethod(s.ctrl(), "linkHandleReadResult", Q_ARG(QVariant, docId), Q_ARG(QVariant, loadTok), Q_ARG(QVariant, QVariant()));
        pump();
        ok = ok && s.call<int>("entryCount") == 2 && parseLinksFile(path).size() == 2;

        s.addLink(u"p1"_s, u"x3"_s, u"t3"_s, 0.6);
        ok = ok && waitUntil([&]() { return s.call<bool>("isIdle", docId); });
        const int writeTok = s.call<int>("docWriteToken", docId);
        QVariantMap fakeFail{ { u"ok"_s, false }, { u"error"_s, u"dup-write"_s } };
        QMetaObject::invokeMethod(s.ctrl(), "linkHandleWriteResult",
            Q_ARG(QVariant, docId), Q_ARG(QVariant, writeTok), Q_ARG(QVariant, 1), Q_ARG(QVariant, QVariantMap()), Q_ARG(QVariant, fakeFail));
        ok = ok && s.call<int>("entryCount") == 3 && s.call<QString>("errorText").isEmpty() && parseLinksFile(path).size() == 3;

        faults.delay(QNetworkAccessManager::GetOperation, path);
        s.openDoc(docId);
        ok = ok && waitUntil([&]() { return !faults.held.empty(); });
        const int currentToken = s.call<int>("docLoadToken", docId);
        QVariantMap missingRaw{{"ok", true}, {"entries", QVariantMap()}};
        QMetaObject::invokeMethod(s.ctrl(), "linkHandleReadResult", Q_ARG(QVariant, docId),
            Q_ARG(QVariant, currentToken), Q_ARG(QVariant, missingRaw));
        ok = ok && faults.release(path) && s.call<QString>("docStatus", docId) == "error"
            && s.addLink("p1", "blocked", "t").isEmpty() && parseLinksFile(path).size() == 3;
        writeRaw(xochitl + u"/doc-corrupt/links.rm"_s, kRmHeader + "{\"link:1\":{\"sourcePageId\":");
        s.openDoc(u"doc-corrupt"_s);
        ok = ok && waitUntil([&]() { return s.call<QString>("docStatus", u"doc-corrupt"_s) == u"error"_s; });
        writeRaw(xochitl + u"/doc-zero/links.rm"_s, QByteArray());
        s.openDoc(u"doc-zero"_s);
        ok = ok && waitUntil([&]() { return s.call<QString>("docStatus", u"doc-zero"_s) == u"error"_s; });
        check(ok && !s.call<QString>("errorText").isEmpty(),
              "AC2: duplicate callbacks, corrupt/zero files, and incomplete page info never prune or wipe");
    }

    {
        const QString docId = u"doc-torn"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        const QByteArray v1 = linksPayload({
            { u"link:v1a"_s, sampleLink(u"p1"_s, u"x1"_s, u"t1"_s, 0.1) },
            { u"link:v1b"_s, sampleLink(u"p1"_s, u"x2"_s, u"t2"_s, 0.3) }
        });
        writeRaw(path, v1);

        faults.clear();
        faults.tearPut(docId + u"/links.rm"_s, 28);
        Session s(code, xochitl, journal, &faults);
        s.openDoc(docId);
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
        s.addLink(u"p1"_s, u"x3"_s, u"t3"_s, 0.6);
        ok = ok && waitUntil([&]() { return s.call<bool>("isIdle", docId); });
        check(ok && !s.call<QString>("errorText").isEmpty() && readRaw(path) == v1 && s.call<int>("entryCount") == 2,
              "recovery: torn write detected by readback and restored immediately");

        faults.clear();
        s.openDoc(docId);
        ok = waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
        faults.tearPut(docId + u"/links.rm"_s, 20);
        faults.failPut(docId + u"/links.rm"_s);
        s.addLink(u"p1"_s, u"x4"_s, u"t4"_s, 0.7);
        ok = ok && waitUntil([&]() { return s.call<bool>("isIdle", docId); }) && readRaw(path).size() == 20;
        faults.clear();
        Session fresh(code, xochitl, journal, &faults);
        fresh.openDoc(docId);
        ok = ok && waitUntil([&]() { return fresh.call<QString>("docStatus", docId) == u"ready"_s; });
        check(ok && fresh.call<int>("entryCount") == 2 && readRaw(path) == v1,
              "recovery: reopen after torn write recovers previous good bytes and heals links.rm");

        faults.clear();
        faults.tearPut(docId + u"/links.rm"_s, 0);
        faults.failPut(docId + u"/links.rm"_s);
        fresh.addLink(u"p1"_s, u"x5"_s, u"t5"_s, 0.8);
        ok = waitUntil([&]() { return fresh.call<bool>("isIdle", docId); }) && readRaw(path).isEmpty();
        faults.clear();
        const QByteArray backup = readRaw(journal);
        ::chmod(path.toUtf8(), 0444);
        Session failedRepair(code, xochitl, journal, &faults);
        failedRepair.openDoc(docId);
        check(waitUntil([&]() { return failedRepair.call<QString>("docStatus", docId) == "error"; })
              && failedRepair.call<bool>("errorChipVisible") && failedRepair.call<int>("entryCount") == 2
              && readRaw(journal) == backup, "recovery: failed repair shows journal links read-only and an error");

        QFile::remove(path);
        ::chmod(journal.toUtf8(), 0000);
        Session unreadable(code, xochitl, journal, &faults);
        unreadable.openDoc(docId);
        bool blocked = waitUntil([&]() { return unreadable.call<QString>("docStatus", docId) == "error"; });
        ::chmod(journal.toUtf8(), 0600);
        check(blocked && unreadable.addLink("p1", "x", "t").isEmpty() && readRaw(journal) == backup,
              "recovery: a missing primary and unreadable journal cannot become a blank snapshot");
        writeRaw(path, {});
        Session freshZero(code, xochitl, journal, &faults);
        freshZero.openDoc(docId);
        ok = ok && waitUntil([&]() { return freshZero.call<QString>("docStatus", docId) == u"ready"_s; });
        check(ok && freshZero.call<int>("entryCount") == 2 && readRaw(path) == v1,
              "recovery: reopen after 0-byte truncation recovers previous good bytes");

        const QByteArray v2 = linksPayload({
            { u"link:v1a"_s, sampleLink(u"p1"_s, u"x1"_s, u"t1"_s, 0.1) },
            { u"link:v1b"_s, sampleLink(u"p1"_s, u"x2"_s, u"t2"_s, 0.3) },
            { u"link:v2c"_s, sampleLink(u"p1"_s, u"x6"_s, u"t6"_s, 0.7) }
        });
        writeRaw(path, v2);
        {
            QSettings js(journal, QSettings::IniFormat);
            js.beginGroup(u"docLinksJournal"_s);
            const QByteArray rec = QJsonDocument(QJsonObject{
                { u"state"_s, u"pending"_s },
                { u"prev"_s, QString::fromUtf8(v1) },
                { u"next"_s, QString::fromUtf8(v2) }
            }).toJson(QJsonDocument::Compact);
            js.setValue(docId, QString::fromUtf8(QUrl::toPercentEncoding(QString::fromUtf8(rec))));
            js.endGroup();
            js.sync();
        }
        Session noRollback(code, xochitl, journal, &faults);
        noRollback.openDoc(docId);
        ok = waitUntil([&]() { return noRollback.call<QString>("docStatus", docId) == u"ready"_s; });
        check(ok && noRollback.call<int>("entryCount") == 3 && readRaw(path) == v2,
              "recovery: valid links.rm never rolls back to stale pending journal copy");

        const QString roDir = tmp.path() + u"/ro-journal"_s;
        QDir().mkpath(roDir);
        ::chmod(roDir.toUtf8().constData(), 0555);
        Session roSess(code, xochitl, roDir + u"/links-journal.conf"_s, &faults);
        roSess.openDoc(docId);
        ok = waitUntil([&]() { return roSess.call<QString>("docStatus", docId) == u"ready"_s; });
        roSess.addLink(u"p1"_s, u"x7"_s, u"t7"_s, 0.9);
        ok = ok && waitUntil([&]() { return roSess.call<bool>("isIdle", docId); });
        ::chmod(roDir.toUtf8().constData(), 0755);
        check(ok && !roSess.call<QString>("errorText").isEmpty() && readRaw(path) == v2,
              "recovery: journal write failure aborts before touching links.rm");
    }

    {
        const QString docA = u"doc-ac3-a"_s, docB = u"doc-ac3-b"_s;
        const QString pathA = xochitl + u"/"_s + docA + u"/links.rm"_s;
        const QString pathB = xochitl + u"/"_s + docB + u"/links.rm"_s;
        const QByteArray goodA = linksPayload({
            { u"link:a1"_s, sampleLink(u"pa1"_s, u"xa1"_s, u"t1"_s, 0.1) },
            { u"link:a2"_s, sampleLink(u"pa1"_s, u"xa2"_s, u"t2"_s, 0.3) }
        });
        const QByteArray goodB = linksPayload({
            { u"link:b1"_s, sampleLink(u"pb1"_s, u"xb1"_s, u"t3"_s, 0.2) }
        });
        writeRaw(pathA, goodA);
        writeRaw(pathB, goodB);

        ::chmod(pathA.toUtf8().constData(), 0444);
        faults.clear();
        Session s(code, xochitl, journal, &faults);
        s.openDoc(docA, { u"pa1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", docA) == u"ready"_s; });
        s.addLink(u"pa1"_s, u"xa3"_s, u"t4"_s, 0.6);
        ok = ok && waitUntil([&]() { return s.call<bool>("isIdle", docA); });
        s.openDoc(docB, { u"pb1"_s });
        ok = ok && waitUntil([&]() { return s.call<QString>("docStatus", docB) == u"ready"_s; });
        ::chmod(pathA.toUtf8().constData(), 0644);
        check(ok && !s.call<QString>("errorText").isEmpty() && s.call<bool>("errorChipVisible")
                  && readRaw(pathA) == goodA && readRaw(pathB) == goodB
                  && s.call<int>("entryCount") == 1 && s.call<int>("markerCount") == 1,
              "AC3: read-only write failure stays visible across notebook switch and preserves both docs");

        faults.clear();
        Session s2(code, xochitl, journal, &faults);
        s2.openDoc(docA, { u"pa1"_s });
        ok = waitUntil([&]() { return s2.call<QString>("docStatus", docA) == u"ready"_s; });
        faults.tearPut(docA + u"/links.rm"_s, 24);
        faults.delay(QNetworkAccessManager::GetOperation, docA + u"/links.rm"_s);
        s2.addLink(u"pa1"_s, u"xa4"_s, u"t4"_s, 0.7);
        ok = ok && waitUntil([&]() { return faults.held.size() == 1; });
        ok = ok && !s2.addLink(u"pa1"_s, u"queued"_s, u"t5"_s).isEmpty();
        s2.openDoc(docB, { u"pb1"_s });
        ok = ok && waitUntil([&]() { return s2.call<QString>("docStatus", docB) == u"ready"_s; });
        ok = ok && faults.release(docA) && waitUntil([&]() { return s2.call<bool>("isIdle", docA); });
        check(ok && s2.call<QString>("errorText").contains("discarded") && s2.call<bool>("errorChipVisible")
                  && readRaw(pathA) == goodA && readRaw(pathB) == goodB
                  && s2.call<int>("entryCount") == 1 && s2.call<int>("markerCount") == 1,
              "AC3: late torn write failure after notebook switch preserves docA and leaves docB untouched");
    }

    auto *touchDev = new QPointingDevice(u"test-touch"_s, 10, QInputDevice::DeviceType::TouchScreen,
        QPointingDevice::PointerType::Finger, QInputDevice::Capability::Position, 10, 0, QString(), QPointingDeviceUniqueId(), &app);
    QWindowSystemInterface::registerInputDevice(touchDev);

    auto *stylusDev = new QPointingDevice(u"test-stylus"_s, 20, QInputDevice::DeviceType::Stylus,
        QPointingDevice::PointerType::Pen, QInputDevice::Capability::Position | QInputDevice::Capability::Pressure, 1, 1,
        QString(), QPointingDeviceUniqueId(), &app);
    QWindowSystemInterface::registerInputDevice(stylusDev);

    {
        const QString docId = u"doc-track-move"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        QDir().mkpath(xochitl + u"/"_s + docId);
        faults.clear();
        SceneSession s(code, xochitl, journal, &faults);
        if (check(s.valid(), "scene: compile production scene + selection + marker QML")) {
            s.openDoc(docId, { u"p1"_s, u"p2"_s });
            bool ok = waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });

            s.setSelection({ u"horizontal"_s }, 200, 240, 120, 0);
            QMetaObject::invokeMethod(s.root(), "triggerPopoutLink");
            check(s.root()->property("lastCrossDocAnchor").toMap().value(u"w"_s).toDouble() == 0.12,
                  "a horizontal stroke can be linked even when its bounds have zero height");

            s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, 200, 240, 120, 72);
            QMetaObject::invokeMethod(s.root(), "triggerPopoutLink");
            const QVariantMap staged = s.root()->property("lastCrossDocAnchor").toMap();
            ok = ok && qAbs(staged.value(u"x"_s).toDouble() - 0.20) < 0.0001
                && qAbs(staged.value(u"y"_s).toDouble() - 0.20) < 0.0001
                && staged.value(u"space"_s).toString() == u"page"_s;

            const QString k1 = s.addLink(u"p1"_s, u"xref:m1"_s, u"t1"_s,
                staged.value(u"x"_s).toDouble(), staged.value(u"y"_s).toDouble(),
                staged.value(u"w"_s).toDouble(), staged.value(u"h"_s).toDouble());
            ok = ok && !k1.isEmpty() && waitUntil([&]() { return s.call<bool>("isIdle", docId); });
            pump(40);
            check(ok && s.call<int>("markerCount") == 1 && s.call<bool>("markerVisible", 0),
                  "scene: popout link creation uses unified selection math and renders marker");

            faults.resetCounts();
            resetQmlLogCounters();
            s.resetSelectionCounters();
            const int vpBeforeIdle = s.call<int>("viewportRevision");
            pump(800);
            check(s.root()->property("selectionGetItemsCalls").toInt() == 0
                      && s.root()->property("selectionGetBoundsCalls").toInt() == 0
                      && s.call<int>("viewportRevision") == vpBeforeIdle
                      && faults.linksPutCount == 0
                      && gQmlLogCount == 0,
                  "idle: zero selection polls, zero marker viewport polls, zero logs, zero writes over 800ms");

            faults.resetCounts();
            resetQmlLogCounters();
            s.resetSelectionCounters();
            s.scene()->setProperty("maPresses", 0);
            s.scene()->setProperty("maMoves", 0);
            s.scene()->setProperty("maReleases", 0);
            const double markerXBefore = s.call<double>("markerX", 0);
            const double markerYBefore = s.call<double>("markerY", 0);

            s.mousePress(QPointF(200, 240));
            for (int step = 1; step <= 5; ++step) {
                s.mouseMove(QPointF(200 + step * 32, 240 + step * 24));
            }
            pump(20);
            const bool midDragClean = qAbs(s.call<double>("markerX", 0) - markerXBefore - 160.0) < 1.5
                && qAbs(s.call<double>("markerY", 0) - markerYBefore - 120.0) < 1.5
                && faults.linksPutCount == 0
                && gQmlLogCount == 0;

            s.mouseRelease(QPointF(360, 360));
            ok = waitUntil([&]() { return faults.linksPutCount == 1 && s.call<bool>("isIdle", docId); });
            pump(30);
            const QJsonObject afterMouse = parseLinksFile(path).value(k1).toObject();
            const double expectedX1 = 0.20 + (160.0 / 800.0);
            const double expectedY1 = 0.20 + (120.0 / 1000.0);
            const double markerXAfter = s.call<double>("markerX", 0);
            const double markerYAfter = s.call<double>("markerY", 0);
            const std::string dragDetail =
                "ok=" + std::to_string(ok)
                + " mid=" + std::to_string(midDragClean)
                + " ma=" + std::to_string(s.scene()->property("maPresses").toInt())
                + "/" + std::to_string(s.scene()->property("maMoves").toInt())
                + "/" + std::to_string(s.scene()->property("maReleases").toInt())
                + " getItems=" + std::to_string(s.root()->property("selectionGetItemsCalls").toInt())
                + " getBounds=" + std::to_string(s.root()->property("selectionGetBoundsCalls").toInt())
                + " puts=" + std::to_string(faults.linksPutCount)
                + " logs=" + std::to_string(gQmlLogCount)
                + " ax=" + std::to_string(afterMouse.value(u"anchorX"_s).toDouble())
                + " expX=" + std::to_string(expectedX1)
                + " mxDelta=" + std::to_string(markerXAfter - markerXBefore);
            check(ok && midDragClean
                      && s.scene()->property("maPresses").toInt() == 1
                      && s.scene()->property("maMoves").toInt() == 5
                      && s.scene()->property("maReleases").toInt() == 1
                      && faults.linksPutCount == 1
                      && gQmlLogCount == 0
                      && qAbs(afterMouse.value(u"anchorX"_s).toDouble() - expectedX1) < 0.001
                      && qAbs(afterMouse.value(u"anchorY"_s).toDouble() - expectedY1) < 0.001
                      && qAbs((markerXAfter - markerXBefore) - 160.0) < 1.5
                      && qAbs((markerYAfter - markerYBefore) - 120.0) < 1.5,
                  "drag: mouse drag preserves native input, aligned during drag with zero mid-drag writes/logs, commits once after release",
                  dragDetail);

            faults.resetCounts();
            resetQmlLogCounters();
            s.mousePress(QPointF(360, 360));
            s.mouseMove(QPointF(364, 360));
            s.mouseRelease(QPointF(364, 360));
            ok = waitUntil([&]() { return faults.linksPutCount == 1 && s.call<bool>("isIdle", docId); });
            const QJsonObject afterSmall = parseLinksFile(path).value(k1).toObject();
            const double expectedSmallX = expectedX1 + (4.0 / 800.0);
            check(ok && faults.linksPutCount == 1 && gQmlLogCount == 0
                      && qAbs(afterSmall.value(u"anchorX"_s).toDouble() - expectedSmallX) < 0.0005,
                  "small move: 0.005 movement persists after completion");

            faults.resetCounts();
            resetQmlLogCounters();
            s.mousePress(QPointF(364, 360));
            s.mouseRelease(QPointF(364, 360));
            pump(50);
            check(faults.linksPutCount == 0 && gQmlLogCount == 0,
                  "no-op tap: zero writes and zero logs when selection did not move");

            faults.resetCounts();
            resetQmlLogCounters();
            s.touchPress(touchDev, 1, QPointF(364, 360));
            s.touchMove(touchDev, 1, QPointF(404, 360));
            s.touchRelease(touchDev, 1, QPointF(404, 360));
            ok = waitUntil([&]() { return faults.linksPutCount == 1 && s.call<bool>("isIdle", docId); });
            const double expectedTouchX = expectedSmallX + (40.0 / 800.0);
            const QJsonObject afterTouch = parseLinksFile(path).value(k1).toObject();
            check(ok && faults.linksPutCount == 1 && gQmlLogCount == 0
                      && qAbs(afterTouch.value(u"anchorX"_s).toDouble() - expectedTouchX) < 0.001,
                  "drag: touch move commits once after release");

            faults.resetCounts();
            resetQmlLogCounters();
            s.stylusDrag(stylusDev, QPointF(404, 360), QPointF(444, 360), [&]() {
                s.touchPress(touchDev, 30, QPointF(50, 50));
                s.touchCancel(touchDev);
                s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, (expectedTouchX + 0.05) * 1000.0, expectedY1 * 1200.0, 120, 72);
            });
            ok = waitUntil([&]() { return faults.linksPutCount == 1 && s.call<bool>("isIdle", docId); });
            const double expectedStylusX = expectedTouchX + 0.05;
            const QJsonObject afterStylus = parseLinksFile(path).value(k1).toObject();
            check(ok && faults.linksPutCount == 1 && gQmlLogCount == 0
                      && qAbs(afterStylus.value(u"anchorX"_s).toDouble() - expectedStylusX) < 0.001,
                  "drag: palm cancellation does not interrupt the stylus move");

            SceneSession reopen(code, xochitl, journal, &faults);
            reopen.openDoc(docId, { u"p1"_s, u"p2"_s });
            ok = reopen.valid() && waitUntil([&]() { return reopen.call<QString>("docStatus", docId) == u"ready"_s; });
            pump(30);
            const double expectedReopenMarkerX = (expectedStylusX + 0.12) * 800.0 + std::round(28.0 * 0.35);
            check(ok && reopen.call<int>("markerCount") == 1
                      && reopen.call<bool>("markerVisible", 0)
                      && qAbs(reopen.call<double>("markerX", 0) - expectedReopenMarkerX) < 2.0,
                  "reopen: persisted moved marker reloads at updated coordinates");

            faults.resetCounts();
            resetQmlLogCounters();
            s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, expectedStylusX * 1000.0, expectedY1 * 1200.0, 120, 72);
            s.touchPress(touchDev, 2, QPointF(300, 300));
            s.touchMove(touchDev, 2, QPointF(380, 380));
            s.touchCancel(touchDev);
            pump(60);
            const QJsonObject afterCancel = parseLinksFile(path).value(k1).toObject();
            check(faults.linksPutCount == 0 && gQmlLogCount == 0
                      && qAbs(afterCancel.value(u"anchorX"_s).toDouble() - expectedStylusX) < 0.001,
                  "cancel: TouchCancel discards move gesture without writing");

            faults.resetCounts();
            resetQmlLogCounters();
            s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, expectedStylusX * 1000.0, expectedY1 * 1200.0, 120, 72);
            s.scene()->setProperty("releaseSnapDx", 24.0);
            s.mousePress(QPointF(300, 300));
            s.mouseRelease(QPointF(300, 300));
            ok = waitUntil([&]() { return faults.linksPutCount == 1 && s.call<bool>("isIdle", docId); });
            const double expectedAfterSnapX = expectedStylusX + (24.0 / 800.0);
            check(ok && faults.linksPutCount == 1 && gQmlLogCount == 0
                      && qAbs(parseLinksFile(path).value(k1).toObject().value(u"anchorX"_s).toDouble() - expectedAfterSnapX) < 0.001,
                  "release order: post-release native bounds update is captured once after recovery from cancel");

            faults.resetCounts();
            resetQmlLogCounters();
            s.resetSelectionCounters();
            s.clearSelection();
            s.mousePress(QPointF(100, 100));
            s.mouseMove(QPointF(180, 180));
            s.mouseRelease(QPointF(180, 180));
            pump(50);
            check(s.root()->property("selectionGetItemsCalls").toInt() == 1
                      && s.root()->property("selectionGetBoundsCalls").toInt() == 0
                      && faults.linksPutCount == 0 && gQmlLogCount == 0,
                  "empty selection: drag without active selection skips bounding-rect calls and writes");

            const double clickMx = s.call<double>("markerX", 0) + 14.0;
            const double clickMy = s.call<double>("markerY", 0) + 10.0;
            s.root()->setProperty("navigateCalls", 0);
            s.root()->setProperty("lastNavigatedTargetDoc", QString());
            s.mousePress(QPointF(clickMx, clickMy));
            s.mouseRelease(QPointF(clickMx, clickMy));
            pump(30);
            check(s.root()->property("navigateCalls").toInt() == 1
                      && s.root()->property("lastNavigatedTargetDoc").toString() == u"t1"_s,
                  "marker click: passive scene observers do not block marker navigation");

            const double currentTrackedX = expectedAfterSnapX;
            faults.resetCounts();
            resetQmlLogCounters();
            s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, currentTrackedX * 1000.0, expectedY1 * 1200.0, 120, 72);
            s.mousePress(QPointF(300, 300));
            s.setSelection({ u"stroke-other"_s }, 700, 700, 120, 72);
            s.mouseRelease(QPointF(500, 500));
            pump(60);
            check(faults.linksPutCount == 0 && gQmlLogCount == 0
                      && qAbs(parseLinksFile(path).value(k1).toObject().value(u"anchorX"_s).toDouble() - currentTrackedX) < 0.001,
                  "selection identity: replacing selection mid-gesture does not move previous link");

            faults.resetCounts();
            resetQmlLogCounters();
            s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, currentTrackedX * 1000.0, expectedY1 * 1200.0, 120, 72);
            s.mousePress(QPointF(300, 300));
            s.mouseMove(QPointF(380, 380));
            s.switchPage(1, u"p2"_s);
            s.mouseRelease(QPointF(380, 380));
            pump(60);
            check(faults.linksPutCount == 0 && gQmlLogCount == 0
                      && qAbs(parseLinksFile(path).value(k1).toObject().value(u"anchorX"_s).toDouble() - currentTrackedX) < 0.001,
                  "navigation: page switch mid-gesture cancels move");

            faults.resetCounts();
            resetQmlLogCounters();
            s.switchPage(0, u"p1"_s);
            s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, currentTrackedX * 1000.0, expectedY1 * 1200.0, 120, 72);
            s.mousePress(QPointF(300, 300));
            s.mouseMove(QPointF(380, 380));
            s.switchPage(1, u"p2"_s);
            s.switchPage(0, u"p1"_s);
            s.mouseRelease(QPointF(380, 380));
            pump(60);
            check(faults.linksPutCount == 0 && gQmlLogCount == 0
                      && qAbs(parseLinksFile(path).value(k1).toObject().value(u"anchorX"_s).toDouble() - currentTrackedX) < 0.001,
                  "navigation: page switch away and back mid-gesture still cancels move");

            const QString docOther = u"doc-track-other"_s;
            QDir().mkpath(xochitl + u"/"_s + docOther);
            faults.resetCounts();
            resetQmlLogCounters();
            s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, currentTrackedX * 1000.0, expectedY1 * 1200.0, 120, 72);
            s.mousePress(QPointF(300, 300));
            s.mouseMove(QPointF(380, 380));
            s.openDoc(docOther, { u"op1"_s });
            ok = waitUntil([&]() { return s.call<QString>("docStatus", docOther) == u"ready"_s; });
            s.mouseRelease(QPointF(380, 380));
            pump(60);
            check(ok && faults.linksPutCount == 0 && gQmlLogCount == 0
                      && qAbs(parseLinksFile(path).value(k1).toObject().value(u"anchorX"_s).toDouble() - currentTrackedX) < 0.001,
                  "navigation: document switch mid-gesture cancels move");

            faults.resetCounts();
            resetQmlLogCounters();
            s.openDoc(docId, { u"p1"_s, u"p2"_s });
            ok = waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
            s.setSelection({ u"stroke-1"_s, u"stroke-2"_s }, currentTrackedX * 1000.0, expectedY1 * 1200.0, 120, 72);
            s.mousePress(QPointF(300, 300));
            s.mouseMove(QPointF(380, 380));
            s.openDoc(docOther, { u"op1"_s });
            s.openDoc(docId, { u"p1"_s, u"p2"_s });
            ok = ok && waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
            s.mouseRelease(QPointF(380, 380));
            pump(60);
            check(ok && faults.linksPutCount == 0 && gQmlLogCount == 0
                      && qAbs(parseLinksFile(path).value(k1).toObject().value(u"anchorX"_s).toDouble() - currentTrackedX) < 0.001,
                  "navigation: document switch away and back mid-gesture still cancels move");
        }
    }

    {
        const QString docId = u"doc-overlap"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        writeRaw(path, linksPayload({
            { u"link:o1"_s, sampleLink(u"p1"_s, u"xo1"_s, u"t1"_s, 0.20) },
            { u"link:o2"_s, sampleLink(u"p1"_s, u"xo2"_s, u"t2"_s, 0.204) }
        }));
        faults.clear();
        resetQmlLogCounters();
        SceneSession s(code, xochitl, journal, &faults);
        s.openDoc(docId, { u"p1"_s });
        bool ok = s.valid() && waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
        s.setSelection({ u"overlap-stroke"_s }, 200, 240, 120, 72);
        s.mousePress(QPointF(200, 240));
        s.mouseMove(QPointF(440, 240));
        s.mouseRelease(QPointF(440, 240));
        pump(60);
        const QJsonObject disk = parseLinksFile(path);
        check(ok && faults.linksPutCount == 0 && gQmlLogCount == 0
                  && qAbs(disk.value(u"link:o1"_s).toObject().value(u"anchorX"_s).toDouble() - 0.20) < 0.0001
                  && qAbs(disk.value(u"link:o2"_s).toObject().value(u"anchorX"_s).toDouble() - 0.204) < 0.0001,
              "overlap: ambiguous overlapping anchors skip move update with zero writes and zero logs");
    }

    {
        const QString docId = u"doc-viewport"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        writeRaw(path, linksPayload({
            { u"link:vp1"_s, sampleLink(u"p1"_s, u"xvp1"_s, u"t1"_s, 0.25) }
        }));
        faults.clear();
        resetQmlLogCounters();
        SceneSession s(code, xochitl, journal, &faults);
        s.setDocumentLoaded(false);
        s.openDoc(docId, { u"p1"_s });
        bool ok = s.valid() && waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
        pump(30);
        const bool hiddenBeforeLoad = !s.call<bool>("markerVisible", 0);

        s.setDocumentLoaded(true);
        pump(30);
        const bool visibleAfterLoad = s.call<bool>("markerVisible", 0);
        const double baseX = s.call<double>("markerX", 0);
        const double baseY = s.call<double>("markerY", 0);

        s.setPan(60.0, 40.0);
        pump(20);
        const double panX = s.call<double>("markerX", 0);
        const double panY = s.call<double>("markerY", 0);
        const bool panTracked = qAbs((baseX - panX) - 60.0) < 1.5 && qAbs((baseY - panY) - 40.0) < 1.5;

        s.setPan(900.0, 0.0);
        pump(20);
        const bool clippedOffscreen = !s.call<bool>("markerVisible", 0);

        s.setPan(0.0, 0.0);
        s.setZoom(1.5);
        pump(20);
        const bool visibleAfterZoom = s.call<bool>("markerVisible", 0);
        const double zoomedX = s.call<double>("markerX", 0);
        const double expectedZoomedX = (0.25 + 0.12) * 800.0 * 1.5 + std::round(28.0 * 0.35);
        const bool zoomTracked = qAbs(zoomedX - expectedZoomedX) < 1.5;

        s.setZoom(1.0);
        s.setSilentPanMode(true);
        pump(20);
        const double preSilentX = s.call<double>("markerX", 0);
        s.touchPress(touchDev, 3, QPointF(200, 200));
        s.touchMove(touchDev, 3, QPointF(250, 200));
        s.touchRelease(touchDev, 3, QPointF(250, 200));
        pump(30);
        const double postSilentX = s.call<double>("markerX", 0);
        const bool silentPanTracked = qAbs((postSilentX - preSilentX) - 50.0) < 1.5;

        QMetaObject::invokeMethod(s.scene(), "applyNativeDrag", Q_ARG(QVariant, 30.0), Q_ARG(QVariant, 0.0));
        pump(150);
        const double settledX = s.call<double>("markerX", 0);
        const double requiredX = postSilentX + 30.0;
        check(qAbs(settledX - requiredX) < 1.5, "marker follows kinetic motion after touch release");
        const int vpAfterGesture = s.call<int>("viewportRevision");
        pump(400);
        s.view().update();
        pump(30);
        auto *transform = s.scene()->findChild<NativeSceneItem *>(u"nativeTransform"_s);
        if (!check(transform != nullptr, "viewport: native transform instrumented")) return 1;
        const int idleReads = transform->projectionReads;
        for (int i = 0; i < 5; ++i) {
            s.view().update();
            pump(30);
        }
        check(transform->projectionReads == idleReads, "unrelated idle frames do not sample the native transform");
        check(ok && hiddenBeforeLoad && visibleAfterLoad && panTracked && clippedOffscreen
                  && visibleAfterZoom && zoomTracked && silentPanTracked
                  && s.call<int>("viewportRevision") == vpAfterGesture
                  && faults.linksPutCount == 0 && gQmlLogCount == 0,
              "viewport: event-driven host ready, pan, offscreen clip, zoom, silent touch pan, and zero idle updates");
    }

    {
        const QString docId = u"doc-cpp-host"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        writeRaw(path, linksPayload({
            { u"link:c1"_s, sampleLink(u"p1"_s, u"xc1"_s, u"t1"_s, 0.20) }
        }));
        faults.clear();
        resetQmlLogCounters();
        SceneSession s(code, xochitl, journal, &faults, true);
        s.openDoc(docId, { u"p1"_s });
        bool ok = s.valid() && waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
        s.setSelection({ u"cpp-stroke"_s }, 200, 240, 120, 72);
        s.touchPress(touchDev, 4, QPointF(200, 240));
        s.touchMove(touchDev, 4, QPointF(280, 240));
        s.touchRelease(touchDev, 4, QPointF(280, 240));
        ok = ok && waitUntil([&]() { return faults.linksPutCount == 1 && s.call<bool>("isIdle", docId); });
        const QJsonObject disk = parseLinksFile(path).value(u"link:c1"_s).toObject();
        check(ok && s.scene()->property("nativePressCount").toInt() == 1
                  && s.scene()->property("nativeMoveCount").toInt() == 1
                  && s.scene()->property("nativeReleaseCount").toInt() == 1
                  && faults.linksPutCount == 1 && gQmlLogCount == 0
                  && qAbs(disk.value(u"anchorX"_s).toDouble() - 0.30) < 0.001,
              "cpp native host: passive PointHandler preserves C++ QQuickItem touch events and commits move once");

        faults.resetCounts();
        using State = QEventPoint::State;
        s.scene()->setProperty("dragMovesSelection", false);
        s.touchPress(touchDev, 1, {50, 50});
        s.touch(touchDev, {s.touchPoint(1, {50, 50}, State::Stationary), s.touchPoint(2, {300, 240}, State::Pressed)});
        s.setSelection({u"cpp-stroke"_s}, 400, 240, 120, 72);
        s.touch(touchDev, {s.touchPoint(1, {50, 50}, State::Released), s.touchPoint(2, {400, 240}, State::Updated)});
        pump(50);
        check(faults.linksPutCount == 0, "lifting the first of two fingers does not commit the move");
        s.setSelection({u"cpp-stroke"_s}, 500, 240, 120, 72);
        s.touchRelease(touchDev, 2, {500, 240});
        ok = waitUntil([&]() { return faults.linksPutCount == 1 && s.call<bool>("isIdle", docId); });
        check(ok && parseLinksFile(path).value(u"link:c1"_s).toObject().value(u"anchorX"_s).toDouble() == 0.5,
              "the last finger to lift commits the final position");
    }

    {
        const QString docId = u"00000000-0000-0000-0000-0000000000a1"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        writeSourceMetadata(xochitl, docId, {});
        writeRaw(path, linksPayload({
            { u"link:existing"_s, sampleLink(u"p1"_s, u"xref:existing"_s, u"t1"_s, 0.25) }
        }));
        faults.clear();
        Session s(code, xochitl, journal, &faults);
        if (check(s.valid(), "AC2: DocumentView compiles cleanly without XoviMessageBroker module")) {
            s.openDoc(docId, { u"p1"_s });
            bool ok = waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
            ok = ok && s.call<int>("entryCount") == 1 && s.call<int>("markerCount") == 1;

            s.invoke("clearToasts");
            const QVariantMap anchor{
                { u"x"_s, 0.2 }, { u"y"_s, 0.3 }, { u"w"_s, 0.1 }, { u"h"_s, 0.05 }, { u"space"_s, u"page"_s }
            };
            QMetaObject::invokeMethod(s.ctrl(), "tocCreateLinkedNotebook", Q_ARG(QVariant, anchor));
            pump(40);
            const QString err = s.call<QString>("createErrorText");
            check(ok && !s.call<bool>("isCreatingLinkedNote") && !s.call<bool>("createTimerRunning")
                      && err.contains(u"xovi-message-broker"_s) && err.contains(u"rm-librarian"_s)
                      && s.call<bool>("errorChipVisible") && s.call<QString>("chipText") == err
                      && s.call<int>("toastCount") == 1 && s.call<QString>("lastToast") == err
                      && s.call<int>("tocXrefCount") == 0 && s.call<int>("navCount") == 0
                      && parseLinksFile(path).size() == 1,
                  "AC2: missing broker still opens docs/links and fails create closed with visible error");

            s.ctrl()->setProperty("linkStorageError", u"Storage err first"_s);
            const bool storageWins = s.call<QString>("chipText") == u"Storage err first"_s;
            s.invoke("dismissErrorChip");
            const bool createRevealed = s.call<QString>("chipText") == err && s.call<bool>("errorChipVisible");
            s.invoke("dismissErrorChip");
            const bool chipCleared = !s.call<bool>("errorChipVisible") && s.call<QString>("chipText").isEmpty();
            check(storageWins && createRevealed && chipCleared,
                  "AC2: error chip prioritizes storage error and dismisses each error independently");
        }
    }

    FakeLibrarian fakeLib;
    gFakeLibrarian = &fakeLib;
    qmlRegisterType<FakeXoviMessageBroker>("net.asivery.XoviMessageBroker", 2, 0, "XoviMessageBroker");

    auto configureFastSession = [](Session &s, int pollMs = 15, int timeoutMs = 4000, int maxAttempts = 40) {
        s.ctrl()->setProperty("linkedNotePollIntervalMs", pollMs);
        s.ctrl()->setProperty("linkedNoteCreateTimeoutMs", timeoutMs);
        s.ctrl()->setProperty("linkedNoteMaxPhaseAttempts", maxAttempts);
    };

    {
        const QString docId = u"00000000-0000-0000-0000-0000000000a2"_s;
        const QString path = xochitl + u"/"_s + docId + u"/links.rm"_s;
        writeSourceMetadata(xochitl, docId, {});
        writeRaw(path, linksPayload({
            { u"link:keep"_s, sampleLink(u"p1"_s, u"xref:keep"_s, u"t1"_s, 0.2) }
        }));

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.absent = true;
        Session s(code, xochitl, journal, &faults);
        configureFastSession(s);
        s.openDoc(docId, { u"p1"_s });
        bool ok = s.valid() && waitUntil([&]() { return s.call<QString>("docStatus", docId) == u"ready"_s; });
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        pump(30);
        check(ok && s.call<int>("entryCount") == 1 && s.call<int>("markerCount") == 1
                  && fakeLib.createCalls == 0 && !s.call<bool>("isCreatingLinkedNote")
                  && s.call<QString>("createErrorText").contains(u"rm-librarian"_s)
                  && s.call<bool>("errorChipVisible") && s.call<int>("toastCount") == 1
                  && s.call<int>("tocXrefCount") == 0 && parseLinksFile(path).size() == 1,
              "AC2: absent librarian keeps docs/links working and fails create closed with zero writes");

        fakeLib.reset(xochitl);
        fakeLib.uninitialized = true;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        pump(30);
        check(fakeLib.createCalls == 0 && !s.call<bool>("isCreatingLinkedNote")
                  && s.call<QString>("createErrorText").contains(u"not initialized"_s)
                  && s.call<int>("toastCount") == 1 && s.call<int>("tocXrefCount") == 0,
              "AC2: uninitialized librarian fails closed before creating any notebook");

        fakeLib.reset(xochitl);
        fakeLib.missingRename = true;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        pump(30);
        check(fakeLib.createCalls == 0 && !s.call<bool>("isCreatingLinkedNote")
                  && s.call<QString>("createErrorText").contains(u"rm-librarian"_s)
                  && s.call<int>("toastCount") == 1 && s.call<int>("tocXrefCount") == 0,
              "AC2: librarian missing renameEntry fails closed before creating any notebook");

        fakeLib.reset(xochitl);
        fakeLib.unexpectedProbe = true;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        pump(30);
        check(fakeLib.createCalls == 0 && !s.call<bool>("isCreatingLinkedNote")
                  && s.call<QString>("createErrorText").contains(u"unexpectedly"_s)
                  && s.call<int>("toastCount") == 1 && s.call<int>("tocXrefCount") == 0,
              "AC2: librarian with unexpected probe reply fails closed before creating any notebook");
    }

    {
        const QString trashDoc = u"00000000-0000-0000-0000-0000000000b1"_s;
        const QString noMetaDoc = u"00000000-0000-0000-0000-0000000000b2"_s;
        const QString errDoc = u"00000000-0000-0000-0000-0000000000b3"_s;
        writeSourceMetadata(xochitl, trashDoc, u"trash"_s);
        writeSourceMetadata(xochitl, errDoc, {});
        writeRaw(xochitl + u"/"_s + errDoc + u"/links.rm"_s, kRmHeader + "{bad-json");

        faults.clear();
        fakeLib.reset(xochitl);
        Session s(code, xochitl, journal, &faults);
        configureFastSession(s);

        s.openDoc(errDoc, { u"p1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", errDoc) == u"error"_s; });
        s.invoke("createLinkedNote");
        pump(30);
        const bool blockedOnStorage = ok && fakeLib.createCalls == 0
            && s.call<QString>("createErrorText").contains(u"unreadable"_s);

        s.openDoc(trashDoc, { u"p1"_s });
        ok = waitUntil([&]() { return s.call<QString>("docStatus", trashDoc) == u"ready"_s; });
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote"); });
        const bool blockedOnTrash = ok && fakeLib.createCalls == 0
            && s.call<QString>("createErrorText").contains(u"Trash"_s);

        s.openDoc(noMetaDoc, { u"p1"_s });
        ok = waitUntil([&]() { return s.call<QString>("docStatus", noMetaDoc) == u"ready"_s; });
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote"); });
        const bool blockedOnMissingMeta = ok && fakeLib.createCalls == 0
            && s.call<QString>("createErrorText").contains(u"metadata"_s);

        check(blockedOnStorage && blockedOnTrash && blockedOnMissingMeta,
              "AC3: unreadable links, Trash parent, and missing source metadata fail closed before createNotebook");
    }

    {
        const QString srcDoc = u"00000000-0000-0000-0000-0000000000c1"_s;
        const QString linksPath = xochitl + u"/"_s + srcDoc + u"/links.rm"_s;
        writeSourceMetadata(xochitl, srcDoc, {});
        QDir().mkpath(xochitl + u"/"_s + srcDoc);

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 30;
        fakeLib.renameDelayMs = 30;
        fakeLib.lookupDelayPolls = 1;
        fakeLib.contentWithDeletedFirstPage = true;

        Session s(code, xochitl, journal, &faults);
        configureFastSession(s, 15, 4000, 40);
        s.openDoc(srcDoc, { u"src-p1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", srcDoc) == u"ready"_s; });

        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return s.call<int>("navCount") == 1 && s.call<bool>("isIdle", srcDoc); }, 2500);

        const QString createdId = fakeLib.createdUuids.isEmpty() ? QString() : fakeLib.createdUuids.first();
        const QRegularExpression safeTempRe(u"^[a-z0-9-]+$"_s);
        const bool tempSafe = safeTempRe.match(fakeLib.lastTempTitle).hasMatch()
            && !FakeLibrarian::isLowerUuid(fakeLib.lastTempTitle)
            && !fakeLib.lastTempTitle.contains(QLatin1Char(','))
            && !fakeLib.lastTempTitle.contains(QLatin1Char('/'));
        const QJsonObject finalMeta = readJsonFile(xochitl + u"/"_s + createdId + u".metadata"_s);
        const QVariantMap nav = s.call<QVariantMap>("lastNav");
        const QVariantMap xref = s.call<QVariantMap>("lastTocXref");
        const QJsonObject diskLinks = parseLinksFile(linksPath);

        const int signalsAfterDone = fakeLib.totalSignalCalls;
        pump(120);
        const bool noIdlePolls = (fakeLib.totalSignalCalls == signalsAfterDone) && !s.call<bool>("createTimerRunning");

        check(ok && tempSafe && fakeLib.createCalls == 1 && fakeLib.renameCalls == 1
                  && fakeLib.lastParentArg.isEmpty()
                  && fakeLib.lastRenameArg == (createdId + u",Linked note"_s)
                  && finalMeta.value(u"visibleName"_s).toString() == u"Linked note"_s
                  && finalMeta.value(u"parent"_s).toString().isEmpty()
                  && s.call<int>("tocXrefCount") == 1
                  && xref.value(u"targetDocId"_s).toString() == createdId
                  && xref.value(u"targetPageKey"_s).toString() == u"live-page-first"_s
                  && nav.value(u"targetDocId"_s).toString() == createdId
                  && nav.value(u"targetPageKey"_s).toString() == u"live-page-first"_s
                  && diskLinks.size() == 1
                  && diskLinks.constBegin().value().toObject().value(u"targetDocId"_s).toString() == createdId
                  && diskLinks.constBegin().value().toObject().value(u"targetPageKey"_s).toString() == u"live-page-first"_s
                  && !s.call<bool>("isCreatingLinkedNote") && s.call<QString>("createErrorText").isEmpty()
                  && noIdlePolls,
              "AC3: root-folder creation verifies temp name, renames, skips deleted cPage, persists link, navigates, stops timer");
    }

    {
        const QString folderId = u"11111111-2222-3333-4444-555555555555"_s;
        const QString srcDoc = u"00000000-0000-0000-0000-0000000000c2"_s;
        writeSourceMetadata(xochitl, srcDoc, folderId);
        QDir().mkpath(xochitl + u"/"_s + srcDoc);

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 25;
        fakeLib.renameDelayMs = 25;
        fakeLib.contentUseLegacyPages = true;

        Session s(code, xochitl, journal, &faults);
        configureFastSession(s, 15, 4000, 40);
        s.openDoc(srcDoc, { u"src-p1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", srcDoc) == u"ready"_s; });

        s.invoke("createLinkedNote");
        s.invoke("createLinkedNote");
        pump(10);
        s.invoke("createLinkedNote");

        ok = ok && waitUntil([&]() { return s.call<int>("navCount") == 1 && s.call<bool>("isIdle", srcDoc); }, 2500);
        const QString createdId = fakeLib.createdUuids.isEmpty() ? QString() : fakeLib.createdUuids.first();
        const QJsonObject finalMeta = readJsonFile(xochitl + u"/"_s + createdId + u".metadata"_s);
        const QVariantMap nav = s.call<QVariantMap>("lastNav");

        check(ok && fakeLib.createCalls == 1 && fakeLib.lastParentArg == folderId
                  && finalMeta.value(u"parent"_s).toString() == folderId
                  && finalMeta.value(u"visibleName"_s).toString() == u"Linked note"_s
                  && nav.value(u"targetDocId"_s).toString() == createdId
                  && nav.value(u"targetPageKey"_s).toString() == u"legacy-page-1"_s
                  && s.call<int>("tocXrefCount") == 1
                  && parseLinksFile(xochitl + u"/"_s + srcDoc + u"/links.rm"_s).size() == 1,
              "AC3: subfolder creation uses parent UUID, legacy pages fallback, and blocks duplicate triggers");

        fakeLib.reset(xochitl);
        fakeLib.createReturnsDirectUuid = true;
        fakeLib.createDelayMs = 20;
        fakeLib.renameDelayMs = 20;
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return s.call<int>("navCount") == 2 && s.call<bool>("isIdle", srcDoc); }, 2500);
        check(ok && fakeLib.createCalls == 1 && fakeLib.lookupCalls == 0 && fakeLib.renameCalls == 1
                  && s.call<QVariantMap>("lastNav").value(u"targetDocId"_s).toString() == fakeLib.createdUuids.first(),
              "AC3: direct UUID reply from librarian verifies metadata, renames, and links without lookup");
    }

    {
        const QString srcDoc = u"00000000-0000-0000-0000-0000000000d1"_s;
        const QString linksPath = xochitl + u"/"_s + srcDoc + u"/links.rm"_s;
        writeSourceMetadata(xochitl, srcDoc, {});

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.lookupNeverFinds = true;
        Session s(code, xochitl, journal, &faults);
        configureFastSession(s, 15, 4000, 3);
        s.openDoc(srcDoc, { u"p1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", srcDoc) == u"ready"_s; });

        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        const int sigs = fakeLib.totalSignalCalls;
        pump(100);
        check(ok && fakeLib.createCalls == 1 && fakeLib.renameCalls == 0
                  && fakeLib.totalSignalCalls == sigs && !s.call<bool>("createTimerRunning")
                  && s.call<QString>("createErrorText").contains(u"unlinked"_s)
                  && s.call<bool>("errorChipVisible") && s.call<int>("toastCount") == 1
                  && s.call<int>("tocXrefCount") == 0 && s.call<int>("navCount") == 0
                  && parseLinksFile(linksPath).isEmpty(),
              "AC3: lookup timeout fails closed, explains unlinked state, stops timer, writes zero links");

        fakeLib.reset(xochitl);
        fakeLib.lookupAmbiguous = true;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        check(ok && fakeLib.createCalls == 1 && fakeLib.lookupCalls == 1 && fakeLib.renameCalls == 0
                  && !s.call<bool>("createTimerRunning")
                  && s.call<QString>("createErrorText").contains(u"Multiple notebooks"_s)
                  && s.call<int>("toastCount") == 1 && s.call<int>("tocXrefCount") == 0
                  && parseLinksFile(linksPath).isEmpty(),
              "AC3: ambiguous lookup fails closed immediately without renaming or linking");
    }

    {
        const QString srcDoc = u"00000000-0000-0000-0000-0000000000e1"_s;
        const QString linksPath = xochitl + u"/"_s + srcDoc + u"/links.rm"_s;
        writeSourceMetadata(xochitl, srcDoc, {});

        faults.clear();
        Session s(code, xochitl, journal, &faults);
        configureFastSession(s, 15, 4000, 10);
        s.openDoc(srcDoc, { u"p1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", srcDoc) == u"ready"_s; });

        const FakeLibrarian::TamperCreated cases[] = {
            FakeLibrarian::TamperWrongName,
            FakeLibrarian::TamperWrongParent,
            FakeLibrarian::TamperCollectionType,
            FakeLibrarian::TamperDeleted,
            FakeLibrarian::TamperStaleTime
        };
        bool allRejected = ok;
        for (const auto tamper : cases) {
            fakeLib.reset(xochitl);
            fakeLib.createReturnsDirectUuid = true;
            fakeLib.createDelayMs = 0;
            fakeLib.tamperCreated = tamper;
            s.invoke("clearToasts");
            s.invoke("createLinkedNote");
            const bool done = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
            allRejected = allRejected && done && fakeLib.renameCalls == 0
                && !s.call<bool>("createTimerRunning") && s.call<int>("toastCount") == 1
                && s.call<int>("tocXrefCount") == 0 && parseLinksFile(linksPath).isEmpty();
        }
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.forcedLookupUuid = srcDoc;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        const bool selfDone = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        allRejected = allRejected && selfDone && fakeLib.renameCalls == 0
            && !s.call<bool>("createTimerRunning") && s.call<int>("tocXrefCount") == 0;

        check(allRejected,
              "AC3: mismatched created metadata (name, parent, type, deleted, stale time, self-id) never renames or links");
    }

    {
        const QString srcDoc = u"00000000-0000-0000-0000-0000000000f1"_s;
        const QString linksPath = xochitl + u"/"_s + srcDoc + u"/links.rm"_s;
        writeSourceMetadata(xochitl, srcDoc, {});

        faults.clear();
        Session s(code, xochitl, journal, &faults);
        configureFastSession(s, 15, 4000, 3);
        s.openDoc(srcDoc, { u"p1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", srcDoc) == u"ready"_s; });

        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.renameRejectReply = u"ERROR: disk full"_s;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        check(ok && fakeLib.renameCalls == 1 && !s.call<bool>("createTimerRunning")
                  && s.call<QString>("createErrorText").contains(fakeLib.lastTempTitle)
                  && s.call<QString>("createErrorText").contains(u"unlinked"_s)
                  && s.call<int>("toastCount") == 1 && s.call<int>("tocXrefCount") == 0
                  && parseLinksFile(linksPath).isEmpty(),
              "AC3: rename rejection fails closed, names temporary notebook and unlinked state, writes zero links");

        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.renameSilentFail = true;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        check(ok && fakeLib.renameCalls == 1 && !s.call<bool>("createTimerRunning")
                  && s.call<QString>("createErrorText").contains(u"rename"_s)
                  && s.call<QString>("createErrorText").contains(u"unlinked"_s)
                  && s.call<int>("toastCount") == 1 && s.call<int>("tocXrefCount") == 0
                  && parseLinksFile(linksPath).isEmpty(),
              "AC3: silent queued rename failure times out, explains unlinked state, writes zero links");

        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.renameDelayMs = 0;
        fakeLib.tamperFinalWrongName = true;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        check(ok && fakeLib.renameCalls == 1 && !s.call<bool>("createTimerRunning")
                  && s.call<QString>("createErrorText").contains(u"did not match"_s)
                  && s.call<int>("tocXrefCount") == 0 && parseLinksFile(linksPath).isEmpty(),
              "AC3: unexpected renamed metadata fails closed immediately without linking");

        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.renameDelayMs = 0;
        fakeLib.contentDelayMs = -1;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        check(ok && fakeLib.renameCalls == 1 && !s.call<bool>("createTimerRunning")
                  && s.call<QString>("createErrorText").contains(u"first page"_s)
                  && s.call<QString>("createErrorText").contains(u"unlinked"_s)
                  && s.call<int>("toastCount") == 1 && s.call<int>("tocXrefCount") == 0
                  && parseLinksFile(linksPath).isEmpty(),
              "AC3: missing .content page discovery timeout fails closed, explains unlinked state, writes zero links");
    }

    {
        const QString docA = u"00000000-0000-0000-0000-0000000001a1"_s;
        const QString docB = u"00000000-0000-0000-0000-0000000001b2"_s;
        writeSourceMetadata(xochitl, docA, {});
        writeSourceMetadata(xochitl, docB, {});
        QDir().mkpath(xochitl + u"/"_s + docA);
        QDir().mkpath(xochitl + u"/"_s + docB);

        faults.clear();
        fakeLib.reset(xochitl);
        Session s(code, xochitl, journal, &faults);
        configureFastSession(s, 15, 4000, 40);
        s.openDoc(docA, { u"pa1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", docA) == u"ready"_s; });

        faults.delay(QNetworkAccessManager::GetOperation, docA + u".metadata"_s);
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return faults.held.size() == 1 && s.call<QString>("createOpPhase") == u"reading_parent"_s; });
        s.openDoc(docB, { u"pb1"_s });
        ok = ok && waitUntil([&]() { return s.call<QString>("docStatus", docB) == u"ready"_s; });
        const bool canceledParent = !s.call<bool>("isCreatingLinkedNote") && !s.call<bool>("createTimerRunning")
            && s.call<QString>("createErrorText").contains(u"leaving"_s);
        ok = ok && faults.release(docA + u".metadata"_s);
        pump(60);
        check(ok && canceledParent && fakeLib.createCalls == 0
                  && s.call<int>("tocXrefCount") == 0 && s.call<int>("navCount") == 0
                  && parseLinksFile(xochitl + u"/"_s + docA + u"/links.rm"_s).isEmpty()
                  && parseLinksFile(xochitl + u"/"_s + docB + u"/links.rm"_s).isEmpty(),
              "AC3: leaving mid-create during reading_parent cancels cleanly and ignores late metadata callback");

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 80;
        s.openDoc(docA, { u"pa1"_s });
        ok = waitUntil([&]() { return s.call<QString>("docStatus", docA) == u"ready"_s; });
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return s.call<QString>("createOpPhase") == u"looking_up"_s; });
        s.openDoc(docB, { u"pb1"_s });
        ok = ok && waitUntil([&]() { return s.call<QString>("docStatus", docB) == u"ready"_s; });
        pump(120);
        check(ok && fakeLib.createCalls == 1 && fakeLib.renameCalls == 0
                  && !s.call<bool>("isCreatingLinkedNote") && !s.call<bool>("createTimerRunning")
                  && s.call<QString>("createErrorText").contains(u"unlinked"_s)
                  && s.call<int>("tocXrefCount") == 0 && s.call<int>("navCount") == 0
                  && parseLinksFile(xochitl + u"/"_s + docA + u"/links.rm"_s).isEmpty()
                  && parseLinksFile(xochitl + u"/"_s + docB + u"/links.rm"_s).isEmpty(),
              "AC3: leaving mid-create during looking_up stops timer, reports unlinked notebook, and creates no link");

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.renameDelayMs = 0;
        s.openDoc(docA, { u"pa1"_s });
        ok = waitUntil([&]() { return s.call<QString>("docStatus", docA) == u"ready"_s; });
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return fakeLib.renameCalls == 1; });
        const QString interruptedTarget = fakeLib.createdUuids.first();
        faults.delay(QNetworkAccessManager::GetOperation, interruptedTarget + u".metadata"_s);
        ok = ok && waitUntil([&]() { return faults.held.size() == 1 && s.call<QString>("createOpPhase") == u"verifying_final"_s; });
        s.openDoc(docB, { u"pb1"_s });
        ok = ok && waitUntil([&]() { return s.call<QString>("docStatus", docB) == u"ready"_s; });
        ok = ok && faults.release(interruptedTarget + u".metadata"_s);
        pump(60);
        const bool lateIgnored = !s.call<bool>("isCreatingLinkedNote")
            && s.call<int>("tocXrefCount") == 0 && s.call<int>("navCount") == 0
            && parseLinksFile(xochitl + u"/"_s + docA + u"/links.rm"_s).isEmpty()
            && parseLinksFile(xochitl + u"/"_s + docB + u"/links.rm"_s).isEmpty();

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 10;
        fakeLib.renameDelayMs = 10;
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return s.call<int>("navCount") == 1 && s.call<bool>("isIdle", docB); }, 2500);
        check(ok && lateIgnored && fakeLib.createCalls == 1 && fakeLib.renameCalls == 1
                  && s.call<int>("tocXrefCount") == 1
                  && s.call<QVariantMap>("lastNav").value(u"targetDocId"_s).toString() == fakeLib.createdUuids.first()
                  && parseLinksFile(xochitl + u"/"_s + docA + u"/links.rm"_s).isEmpty()
                  && parseLinksFile(xochitl + u"/"_s + docB + u"/links.rm"_s).size() == 1,
              "AC3: leaving during verifying_final ignores late callback and allows clean creation in new notebook");
    }

    {
        const QString srcDoc = u"00000000-0000-0000-0000-0000000002a1"_s;
        const QString linksPath = xochitl + u"/"_s + srcDoc + u"/links.rm"_s;
        writeSourceMetadata(xochitl, srcDoc, {});
        QDir().mkpath(xochitl + u"/"_s + srcDoc);

        faults.clear();
        fakeLib.reset(xochitl);
        Session s(code, xochitl, journal, &faults);
        configureFastSession(s, 15, 200, 40);
        s.openDoc(srcDoc, { u"p1"_s });
        bool ok = waitUntil([&]() { return s.call<QString>("docStatus", srcDoc) == u"ready"_s; });

        fakeLib.renameProbeReply = u"ERROR: unsupported signal"_s;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        pump(30);
        check(ok && fakeLib.createCalls == 0 && !s.call<bool>("isCreatingLinkedNote")
                  && s.call<QString>("createErrorText").contains(u"renameEntry"_s)
                  && s.call<int>("toastCount") == 1 && s.call<int>("tocXrefCount") == 0,
              "AC2: unsupported renameEntry error reply fails preflight before creating any notebook");

        fakeLib.reset(xochitl);
        s.invoke("clearToasts");
        QMetaObject::invokeMethod(s.ctrl(), "tocCreateLinkedNotebook", Q_ARG(QVariant, QVariant()));
        pump(30);
        const bool nullAnchorBlocked = fakeLib.createCalls == 0 && !s.call<bool>("isCreatingLinkedNote")
            && !s.call<QString>("createErrorText").isEmpty() && s.call<int>("toastCount") == 1
            && s.call<int>("tocXrefCount") == 0 && s.call<int>("navCount") == 0;

        s.openDoc(srcDoc, { u"p1"_s }, true);
        ok = waitUntil([&]() { return s.call<QString>("docStatus", srcDoc) == u"ready"_s; });
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        pump(30);
        const bool missingPageBlocked = ok && fakeLib.createCalls == 0 && !s.call<bool>("isCreatingLinkedNote")
            && !s.call<QString>("createErrorText").isEmpty() && s.call<int>("toastCount") == 1
            && s.call<int>("tocXrefCount") == 0 && s.call<int>("navCount") == 0;
        check(nullAnchorBlocked && missingPageBlocked,
              "AC3: missing selection anchor or page ID fails closed before createNotebook");

        s.openDoc(srcDoc, { u"p1"_s });
        ok = waitUntil([&]() { return s.call<QString>("docStatus", srcDoc) == u"ready"_s; });
        faults.clear();
        fakeLib.reset(xochitl);
        faults.delay(QNetworkAccessManager::GetOperation, srcDoc + u".metadata"_s);
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return !faults.held.empty(); });
        pump(320);
        const bool timedOutWhileStalled = !s.call<bool>("isCreatingLinkedNote")
            && !s.call<bool>("createTimerRunning") && s.call<int>("toastCount") == 1
            && s.call<QString>("createErrorText").contains(u"Timed out"_s);
        ok = ok && faults.release();
        pump(60);
        check(ok && timedOutWhileStalled && fakeLib.createCalls == 0 && fakeLib.renameCalls == 0
                  && s.call<int>("tocXrefCount") == 0 && parseLinksFile(linksPath).isEmpty(),
              "AC3: stalled source metadata read times out at deadline and ignores late callback");

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.lostCreateReply = true;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        const QString lostErr = s.call<QString>("createErrorText");
        check(ok && fakeLib.createCalls == 1 && !s.call<bool>("createTimerRunning")
                  && lostErr.contains(fakeLib.lastTempTitle) && lostErr.contains(u"unlinked"_s)
                  && !lostErr.contains(u"No linked note was created"_s)
                  && s.call<int>("tocXrefCount") == 0 && parseLinksFile(linksPath).isEmpty(),
              "AC3: empty createNotebook reply warns temporary notebook may exist unlinked");

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.lookupErrorReply = u"ERROR: library busy"_s;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        const QString lookupBusyErr = s.call<QString>("createErrorText");
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.lookupErrorReply = u"0a1b2c3d-0000-4000-8000-000000000001\tbad-extra"_s;
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        const QString lookupGarbErr = s.call<QString>("createErrorText");
        check(ok && lookupBusyErr.contains(u"unlinked"_s) && lookupBusyErr.contains(u"doclinks-tmp-"_s)
                  && lookupGarbErr.contains(u"unlinked"_s) && lookupGarbErr.contains(u"doclinks-tmp-"_s)
                  && s.call<int>("tocXrefCount") == 0 && parseLinksFile(linksPath).isEmpty(),
              "AC3: lookup error or malformed reply after createNotebook names temp notebook and unlinked state");

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.renameDelayMs = 0;
        fakeLib.contentDelayMs = -1;
        configureFastSession(s, 15, 2500, 40);
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return fakeLib.renameCalls == 1; }, 1500);
        const QString movedStem = xochitl + u"/"_s + fakeLib.createdUuids.first();
        pump(60);
        QJsonObject movedMeta = readJsonFile(movedStem + u".metadata"_s);
        movedMeta.insert(u"parent"_s, u"trash"_s);
        writeRaw(movedStem + u".metadata"_s, QJsonDocument(movedMeta).toJson(QJsonDocument::Compact));
        writeRaw(movedStem + u".content"_s, R"({"pages":["first-page"]})");
        ok = ok && waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        check(ok && !s.call<bool>("createTimerRunning") && s.call<int>("tocXrefCount") == 0
                  && s.call<int>("navCount") == 0 && parseLinksFile(linksPath).isEmpty(),
              "AC3: target moved to Trash while .content is pending fails closed without linking");

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.renameDelayMs = 0;
        fakeLib.contentAllDeletedWithLegacy = true;
        configureFastSession(s, 15, 2000, 3);
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        check(ok && !s.call<bool>("createTimerRunning") && s.call<QString>("createErrorText").contains(u"first page"_s)
                  && s.call<int>("tocXrefCount") == 0 && s.call<int>("navCount") == 0 && parseLinksFile(linksPath).isEmpty(),
              "AC3: deleted cPages entry never falls back to legacy pages array");

        faults.clear();
        fakeLib.reset(xochitl);
        fakeLib.createDelayMs = 0;
        fakeLib.omitTargetParent = true;
        configureFastSession(s, 15, 2000, 10);
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        const bool targetMissingParentRejected = ok && fakeLib.createCalls == 1 && fakeLib.renameCalls == 0
            && s.call<int>("tocXrefCount") == 0 && parseLinksFile(linksPath).isEmpty();

        const QString noParentDoc = u"00000000-0000-0000-0000-0000000002a2"_s;
        writeRaw(xochitl + u"/"_s + noParentDoc + u".metadata"_s, R"({"type":"DocumentType","visibleName":"Source no parent"})");
        fakeLib.reset(xochitl);
        s.openDoc(noParentDoc, { u"p1"_s });
        ok = waitUntil([&]() { return s.call<QString>("docStatus", noParentDoc) == u"ready"_s; });
        s.invoke("clearToasts");
        s.invoke("createLinkedNote");
        ok = ok && waitUntil([&]() { return !s.call<bool>("isCreatingLinkedNote") && !s.call<QString>("createErrorText").isEmpty(); }, 1500);
        check(targetMissingParentRejected && ok && fakeLib.createCalls == 0 && s.call<int>("tocXrefCount") == 0,
              "AC3: missing parent field in source or target metadata is rejected instead of treated as root");
    }

    gFakeLibrarian = nullptr;

    if (gFailures > 0) {
        std::cerr << "\n" << gFailures << " check(s) failed.\n";
        return 1;
    }
    std::cout << "\nAll doc-links preservation, tracking, and librarian creation checks passed.\n";
    return 0;
}

#include "doc-links-harness.moc"
