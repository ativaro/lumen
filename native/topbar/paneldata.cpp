// SPDX-License-Identifier: MIT
#include "paneldata.h"
#include <QSettings>
#include <QUuid>
#include <QApplication>
#include <QFont>
#include <QLabel>
#include <QStylePainter>
#include <QStyleOption>
#include <QQuickItem>
#include <QCursor>
#include <QDBusConnection>
#include <QDBusConnectionInterface>
#include <QJsonArray>
#include <QDBusInterface>
#include <QDBusServiceWatcher>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <QDBusArgument>
#include <QDir>
#include <QDateTime>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonObject>
#include <QPalette>
#include <QPainterPath>
#include <KWindowEffects>
#include <QQuickWindow>
#include <QRegularExpression>
#include <QScreen>
#include <QStandardPaths>
#include <utility>
#include <limits>
#include <LayerShellQt/Window>

namespace {
QVariantMap mediaMap(const QVariant &value){
    if(value.metaType()==QMetaType::fromType<QVariantMap>())return value.toMap();
    if(value.metaType()==QMetaType::fromType<QDBusArgument>() && qvariant_cast<QDBusArgument>(value).currentSignature()=="a{sv}")return qdbus_cast<QVariantMap>(value);
    return {};
}
QString mediaArtist(const QVariant &value){
    if(value.metaType()==QMetaType::fromType<QStringList>())return value.toStringList().join(", ").left(300);
    if(value.metaType()==QMetaType::fromType<QDBusArgument>() && qvariant_cast<QDBusArgument>(value).currentSignature()=="as")return qdbus_cast<QStringList>(value).join(", ").left(300);
    // Malformed third-party metadata must not reach Qt's fatal typed demarshaller.
    return {};
}
class ButtonTip:public QLabel {
public:
    ButtonTip():QLabel(nullptr,Qt::ToolTip){
        setObjectName("lumenButtonTooltip");setMargin(6);setTextFormat(Qt::PlainText);setWordWrap(true);
        setForegroundRole(QPalette::ToolTipText);setFocusPolicy(Qt::NoFocus);
        setAttribute(Qt::WA_ShowWithoutActivating);setAttribute(Qt::WA_TransparentForMouseEvents);
    }
protected:
    void paintEvent(QPaintEvent *event) override{
        QStylePainter painter(this);QStyleOption option;option.initFrom(this);
        painter.drawPrimitive(QStyle::PE_PanelTipLabel,option);painter.end();QLabel::paintEvent(event);
    }
};
QString standaloneClipboardOwner(const QDBusConnection &bus){
    auto *daemon=bus.interface();
    if(!daemon)return {};
    const auto manager=daemon->serviceOwner("org.kde.klipper");
    if(!manager.isValid() || manager.value().isEmpty())return {};
    const auto plasma=daemon->serviceOwner("org.kde.plasmashell");
    if(!plasma.isValid())
        return plasma.error().name()=="org.freedesktop.DBus.Error.NameHasNoOwner" ? manager.value() : QString{};
    if(plasma.value()==manager.value())return {};
    const auto managerPid=daemon->servicePid(manager.value());
    const auto plasmaPid=daemon->servicePid(plasma.value());
    return managerPid.isValid() && plasmaPid.isValid() && managerPid.value()!=plasmaPid.value() ? manager.value() : QString{};
}
QVariantMap nativePalette(){
    const auto p=QApplication::palette();
    return {{"window",p.color(QPalette::Window).name()},{"base",p.color(QPalette::Base).name()},
        {"text",p.color(QPalette::WindowText).name()},{"muted",p.color(QPalette::PlaceholderText).name()},
        {"border",p.color(QPalette::Mid).name()},{"alternate",p.color(QPalette::AlternateBase).name()},
        {"accent",p.color(QPalette::Highlight).name()},{"onAccent",p.color(QPalette::HighlightedText).name()}};
}
}

QStringList PanelData::pinnedApps() const {
    return QSettings("Lumen","Assistant").value("topbar/pinnedApps",QStringList{
        "preferred://browser","lumen-files.desktop","lumen.desktop",
        "org.kde.kate.desktop","steam.desktop","org.kde.elisa.desktop"}).toStringList();
}
void PanelData::setPinnedApps(QStringList apps) {
    for(const auto &id:apps)if(id.isEmpty() || id.size()>4096 || id.contains(QRegularExpression("[\\x00-\\x1f]")))return;
    apps.removeDuplicates();
    if(apps==pinnedApps())return;
    QSettings settings("Lumen","Assistant");settings.setValue("topbar/pinnedApps",apps);settings.sync();
    if(settings.status()!=QSettings::NoError){fail(tr("Die angehefteten Apps konnten nicht gespeichert werden."));return;}
    emit pinnedAppsChanged();
}
QString PanelData::userName() const {return qEnvironmentVariable("USER",QDir::home().dirName());}

PanelData::PanelData(QObject *parent):QObject(parent) {
    connect(this,&PanelData::playersChanged,this,&PanelData::currentPlayerChanged);
    auto font=QApplication::font();font.setPixelSize(14);QApplication::setFont(font);
    connect(&m_settingsWatcher,&QFileSystemWatcher::fileChanged,this,&PanelData::readLayout);
    connect(&m_settingsWatcher,&QFileSystemWatcher::directoryChanged,this,&PanelData::readLayout);
    readLayout();
    m_jobsRenew.setInterval(4500);
    connect(&m_jobsRenew,&QTimer::timeout,this,[this]{emit JobControl(m_jobsToken,"watch",{});});
    auto plasmaOwner=new QDBusServiceWatcher("org.kde.plasmashell",QDBusConnection::sessionBus(),
        QDBusServiceWatcher::WatchForOwnerChange,this);
    connect(plasmaOwner,&QDBusServiceWatcher::serviceOwnerChanged,this,[this](const QString &,const QString &,const QString &owner){
        if(m_jobsToken.isEmpty())return;
        m_desktopJobs={{"unavailable",true}};emit desktopJobsChanged();
        if(!owner.isEmpty())connectJobs();
    });
    m_taskDirectory=qEnvironmentVariable("LUMEN_DATA",QDir(qEnvironmentVariable("XDG_STATE_HOME",QDir::homePath()+"/.local/state")).filePath("lumen"));
    m_taskRefresh.setSingleShot(true);m_taskRefresh.setInterval(200);
    connect(&m_taskRefresh,&QTimer::timeout,this,&PanelData::refresh);
    const auto taskChanged=[this]{watchTasks();m_taskRefresh.start();};
    connect(&m_taskWatcher,&QFileSystemWatcher::directoryChanged,this,taskChanged);
    connect(&m_taskWatcher,&QFileSystemWatcher::fileChanged,this,taskChanged);
    watchTasks();
    auto bus=QDBusConnection::sessionBus();
    bus.registerService("org.kde.kappmenuview");
    auto viewWatcher=new QDBusServiceWatcher("org.kde.kappmenuview",bus,QDBusServiceWatcher::WatchForUnregistration,this);
    connect(viewWatcher,&QDBusServiceWatcher::serviceUnregistered,this,[]{QDBusConnection::sessionBus().registerService("org.kde.kappmenuview");});
    auto owners=new QDBusServiceWatcher("org.mpris.MediaPlayer2*",bus,QDBusServiceWatcher::WatchForOwnerChange,this);
    owners->addWatchedService("org.kde.plasmashell");
    connect(owners,&QDBusServiceWatcher::serviceOwnerChanged,this,&PanelData::mediaOwnerChanged);
    bus.connect({},"/org/mpris/MediaPlayer2","org.freedesktop.DBus.Properties","PropertiesChanged","sa{sv}as",this,SLOT(mediaPropertiesChanged(QString,QVariantMap,QStringList)));
    QTimer::singleShot(0,this,&PanelData::refreshMedia);
    const QString directory=qEnvironmentVariable("LUMEN_BIN_DIR",QCoreApplication::applicationDirPath());
    const QString local=QDir(directory).filePath("lumen-panel");
    m_helper=QFileInfo(local).isExecutable()?local:QStandardPaths::findExecutable("lumen-panel");
    connect(&m_menuReads,&MenuReads::detailsReady,this,[this](const QString &topic,const QVariantMap &details){
        updateDetails(topic,details);emit controlFinished(topic+":inspect",0);
    });
    connect(&m_menuReads,&MenuReads::retry,this,[this](const QString &topic){
        if(controlBusy())m_deferredInspections.insert(topic);
        else if(!m_inspections.contains(topic))runHelper({"--system-topic",topic},topic+":inspect");
    });
    m_menuReads.start(m_helper);
    m_conversation=new Conversation(m_helper,this);
    connect(m_conversation,&Conversation::finished,this,[this](const QString &action,const QString &error){
        if(action.isEmpty())return;
        if(error.isEmpty())emit controlFinished(action,0);else actionError(action,error);
    });
    m_snapshot={{"apps",QVariantList{}},{"system",QVariantMap{}},{"operations",QVariantMap{}},{"palette",nativePalette()}};
    m_read.setProcessChannelMode(QProcess::SeparateChannels);m_timeout.setSingleShot(true);m_timeout.setInterval(15000);
    connect(&m_timeout,&QTimer::timeout,this,[this]{m_read.kill();fail(tr("Die Systemdaten antworten gerade nicht."));});
    connect(&m_read,&QProcess::readyReadStandardError,this,[this]{m_read.readAllStandardError();});
    connect(&m_read,&QProcess::readyReadStandardOutput,this,[this]{if(m_read.bytesAvailable()>1024*1024){m_read.kill();fail(tr("Ungültige Systemdaten."));}});
    connect(&m_read,&QProcess::errorOccurred,this,[this](QProcess::ProcessError e){if(e==QProcess::FailedToStart){m_timeout.stop();fail(tr("Der Lumen-Leistenhelfer konnte nicht gestartet werden."));}});
    connect(&m_read,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),this,[this](int code,QProcess::ExitStatus status){
        m_timeout.stop();if(m_ignoreRead){m_ignoreRead=false;QTimer::singleShot(0,this,&PanelData::refresh);return;}const auto bytes=m_read.readAllStandardOutput();
        if(code || status!=QProcess::NormalExit || bytes.size()>1024*1024){fail(tr("Die Systemdaten konnten nicht geladen werden."));return;}
        QJsonParseError error;const auto document=QJsonDocument::fromJson(bytes,&error);
        if(error.error!=QJsonParseError::NoError || !document.isObject() || document["version"].toInt()!=1 || !document["apps"].isArray()){
            fail(tr("Ungültige Systemdaten."));return;
        }
        auto next=document.object().toVariantMap();
        if(document["palette"].isNull()){
            if(QApplication::palette().resolveMask()){QPalette system;system.setResolveMask(0);QApplication::setPalette(system);}
            next["palette"]=nativePalette();
        }else if(next["palette"]!=m_snapshot.value("palette") || !QApplication::palette().resolveMask()){
            applyPalette(next["palette"].toMap());
        }
        if(!m_error.isEmpty()){m_error.clear();emit errorChanged();}
        if(next.take("menuReadProtocol").toInt()==1)m_menuReads.start(m_helper,next.value("language").toString());
        if(next!=m_snapshot){m_snapshot=std::move(next);emit changed();}
    });
    m_poll.setInterval(10000);connect(&m_poll,&QTimer::timeout,this,&PanelData::refresh);m_poll.start();
    QTimer::singleShot(0,this,&PanelData::refresh);
}
PanelData::~PanelData(){
    m_poll.stop();m_timeout.stop();m_read.disconnect(this);
    // QProcess may emit finished while its destructor waits; our other members must still exist.
    if(m_read.state()!=QProcess::NotRunning){m_read.kill();m_read.waitForFinished(1000);}
    for(auto command:findChildren<QProcess*>(QString(),Qt::FindDirectChildrenOnly)){
        command->disconnect(this);
        if(command->state()!=QProcess::NotRunning){command->kill();command->waitForFinished(1000);}
    }
}
void PanelData::fail(const QString &message){if(message!=m_error){m_error=message;emit errorChanged();}}
void PanelData::refresh(){if(m_read.state()!=QProcess::NotRunning || controlBusy())return;if(m_helper.isEmpty()){fail(tr("Lumen ist nicht vollständig installiert."));return;}m_read.start(m_helper,{"--bar-snapshot"});m_timeout.start();}
void PanelData::watchTasks(){
    for(const auto &path:{m_taskDirectory,QFileInfo(m_taskDirectory).absolutePath(),QDir(m_taskDirectory).filePath("lumen.sqlite3"),QDir(m_taskDirectory).filePath("lumen.sqlite3-wal")})
        if(QFileInfo::exists(path) && !m_taskWatcher.files().contains(path) && !m_taskWatcher.directories().contains(path))m_taskWatcher.addPath(path);
}
void PanelData::applyPalette(const QVariantMap &colors){
    const QList<QPair<QPalette::ColorRole,QString>> roles={{QPalette::Window,"window"},{QPalette::Base,"base"},
        {QPalette::WindowText,"text"},{QPalette::Text,"text"},{QPalette::ButtonText,"text"},{QPalette::Button,"window"},
        {QPalette::Mid,"border"},{QPalette::Midlight,"alternate"},{QPalette::Highlight,"accent"},
        {QPalette::HighlightedText,"onAccent"},{QPalette::PlaceholderText,"muted"},{QPalette::AlternateBase,"alternate"}};
    auto p=QApplication::palette();for(const auto &[role,key]:roles){const QColor color(colors[key].toString());if(color.isValid())p.setColor(role,color);}for(auto role:{QPalette::WindowText,QPalette::Text,QPalette::ButtonText})p.setColor(QPalette::Disabled,role,QColor(colors["muted"].toString()));
    p.setColor(QPalette::ToolTipBase,QColor(colors["window"].toString()));p.setColor(QPalette::ToolTipText,QColor(colors["text"].toString()));QApplication::setPalette(p);
}
void PanelData::tooltip(QQuickItem *anchor,const QString &text){
    if(text.isEmpty()){
        if(m_tooltipOwner==anchor){if(m_tooltip)m_tooltip->hide();disconnect(m_tooltipDestroyed);m_tooltipOwner.clear();}
        return;
    }
    if(!anchor || !anchor->window() || !anchor->window()->isVisible() || !anchor->isVisible() || !anchor->isEnabled())return;
    if(m_tooltipOwner!=anchor){
        disconnect(m_tooltipDestroyed);m_tooltipOwner=anchor;
        m_tooltipDestroyed=connect(anchor,&QObject::destroyed,this,[this]{if(m_tooltip)m_tooltip->hide();m_tooltipOwner.clear();});
    }
    auto position=anchor->mapToGlobal(QPointF(0,anchor->height()+6)).toPoint();
    const auto bounds=anchor->window()->screen()->availableGeometry().adjusted(4,4,-4,-4);
    if(!m_tooltip)m_tooltip=std::make_unique<ButtonTip>();
    m_tooltip->setScreen(anchor->window()->screen());m_tooltip->setMaximumSize(qMin(360,bounds.width()),bounds.height());
    m_tooltip->setText(text.left(4096));m_tooltip->setWordWrap(m_tooltip->fontMetrics().horizontalAdvance(m_tooltip->text())>m_tooltip->maximumWidth()-12);
    m_tooltip->adjustSize();m_tooltip->winId();
    position.setX(qBound(bounds.left(),position.x(),bounds.right()-m_tooltip->width()+1));
    position.setY(qBound(bounds.top(),position.y(),bounds.bottom()-m_tooltip->height()+1));
    // Wayland popups need the layer window as transient parent before they are shown.
    m_tooltip->windowHandle()->setTransientParent(anchor->window());m_tooltip->move(position);m_tooltip->show();
}
void PanelData::start(const QStringList &arguments){
    if(m_helper.isEmpty() || !QProcess::startDetached(m_helper,arguments))fail(tr("Die Aktion konnte nicht gestartet werden."));
}
void PanelData::startApp(const QString &name,const QStringList &arguments,const QStringList &helperArguments){
    // The existing helper also resolves standalone installations without sibling launchers.
    const auto binary=QFileInfo(m_helper).dir().filePath("lumen-"+name);
    if(m_helper.isEmpty() || !QFileInfo(binary).isExecutable()){start(helperArguments);return;}
    if(!QProcess::startDetached(binary,arguments))fail(tr("Die Aktion konnte nicht gestartet werden."));
}
bool PanelData::launchDesktop(const QString &desktopId){
    // kstart runs KDE's own launcher (KIO) in a separate process; false lets the caller fall back.
    static const QRegularExpression valid(QStringLiteral("^[A-Za-z0-9_.+-]{1,255}$"));
    QString id=desktopId;if(id.endsWith(QStringLiteral(".desktop")))id.chop(8);
    if(!valid.match(id).hasMatch())return false;
    const auto kstart=QStandardPaths::findExecutable(QStringLiteral("kstart"));
    return !kstart.isEmpty() && QProcess::startDetached(kstart,{QStringLiteral("--application"),id});
}
void PanelData::launch(const QString &action,const QString &value){
    if(action=="search")startApp("search",{},{"--search"});
    else if(action=="voice")startApp("search",{"--voice"},{"--voice"});
    else if(action=="files")startApp("files",{},{"--open-app","files"});
    else if(action=="transfers")startApp("files",{"--transfers"},{"--topbar-files-view","transfers"});
    else if(action=="downloads"){
        const auto path=QStandardPaths::writableLocation(QStandardPaths::DownloadLocation);
        if(!path.isEmpty())startApp("files",{path},{"--topbar-files-view","downloads"});
    }
    else if(action=="tasks")startApp("agent-app",{"--page","tasks"},{"--open-page","tasks"});
    else if(action=="notifications")startApp("notification",{},{"--open-app","notification"});
    else if(action=="settings")startApp("settings",{},{"--settings"});
    else if(action=="transfer"){
        static const QRegularExpression id(QStringLiteral("^[a-f0-9]{32}$"));
        if(id.match(value).hasMatch())start({"--topbar-transfer",value});
    }else if(action=="app"){
        static const QRegularExpression safeId(QStringLiteral("^[a-z0-9-]+$"));
        if(!safeId.match(value).hasMatch())return;
        for(const auto &entry:m_snapshot["apps"].toList())if(entry.toMap()["id"].toString()==value){
            startApp(value=="lumen"?QStringLiteral("agent-app"):value,{},{"--open-app",value});return;
        }
    }
}
void PanelData::actionError(const QString &action,const QString &message){
    m_actionError=message;emit errorChanged();emit controlFailed(action);
}
void PanelData::control(const QString &action,int value){
    static const QStringList actions={"volume","brightness","mute","network","network-profiles","network-editor","hotspot","hidden-wifi","wireguard-import","proxy","audio","bluetooth","firewall","display","appearance","hardware","desktop-settings","lock","search"};
    if(!actions.contains(action))return;
    const bool numeric=action=="volume" || action=="brightness";
    if(numeric && (value<0 || value>100))return;
    QStringList arguments={"--control",action};if(numeric)arguments.append({"--value",QString::number(value)});
    runHelper(arguments,action,value);
}
void PanelData::updateDetails(const QString &topic,const QVariantMap &details){
    m_detailAge[topic].start();
    if(m_details.value(topic)!=details){m_details[topic]=details;emit detailsChanged();}
    if(topic=="activity" && m_snapshot.value(topic)!=details){m_snapshot[topic]=details;emit changed();}
}
void PanelData::inspect(const QString &topic){
    if(!QStringList{"network","audio","activity","recent"}.contains(topic))return;
    if(controlBusy()){m_deferredInspections.insert(topic);return;}
    if(m_inspections.contains(topic))return;
    if(m_menuReads.request(topic,m_snapshot.value("language").toString()))return;
    const auto age=m_detailAge.constFind(topic);
    if(age!=m_detailAge.cend() && age->elapsed()<2000)return;
    runHelper({"--system-topic",topic},topic+":inspect");
}
void PanelData::systemAction(const QString &topic,const QString &action,const QString &target,int value){
    if(!QStringList{"network","audio","activity","recent"}.contains(topic) || action.size()>64 || target.size()>4096 || target.contains(QChar::Null) || controlBusy())return;
    const auto payload=QJsonDocument(QJsonObject{{"action",action},{"target",target},{"value",value}}).toJson(QJsonDocument::Compact);
    runHelper({"--system-topic",topic,"--system-action"},topic+":"+action+":"+target,value,payload);
}
QString PanelData::attachNote(int pid){
    const QString action="note:"+QUuid::createUuid().toString(QUuid::WithoutBraces);
    QTimer::singleShot(0,this,[this,pid,action]{
        if(pid<2){actionError(action,tr("Ungültiges Notes-Fenster."));return;}
        runHelper({"--topbar-note",QString::number(pid)},action);
    });
    return action;
}
QString PanelData::ask(const QString &prompt,const QVariantMap &note){
    const QString action="ask:"+QUuid::createUuid().toString(QUuid::WithoutBraces);
    const auto reject=[&](const QString &message){QTimer::singleShot(0,this,[this,action,message]{actionError(action,message);});return action;};
    if(prompt.trimmed().isEmpty() || prompt.size()>4000 || prompt.contains(QChar::Null))return reject(tr("Bitte eine Frage mit höchstens 4000 Zeichen eingeben."));
    if(m_helper.isEmpty())return reject(tr("Lumen ist nicht vollständig installiert."));
    if(!note.isEmpty()){
        const auto object=QJsonObject::fromVariantMap(note);
        if(QJsonDocument(object).toJson(QJsonDocument::Compact).size()>16000)return reject(tr("Ungültige Notes-Auswahl."));
    }
    QTimer::singleShot(0,this,[this,action,prompt,note]{m_conversation->submit(prompt,note,action);});
    return action;
}
// Each open monitor shares a subscription. The Plasma host sends summaries only
// while the transfer view is visible. Paths and job payloads stay with the owner.
void PanelData::watchJobs(QQuickWindow *window,bool show){
    if(!window)return;
    if(!show){
        if(!m_jobWindows.contains(window))return;
        disconnect(m_jobWindows.take(window));
        if(m_jobWindows.isEmpty()){
            emit JobControl(m_jobsToken,"stop",{});
            m_jobsToken.clear();m_jobsRenew.stop();m_desktopJobs.clear();
            emit desktopJobsChanged();
        }
        return;
    }
    if(m_jobWindows.contains(window))return;
    m_jobWindows.insert(window,connect(window,&QObject::destroyed,this,[this,window]{watchJobs(window,false);}));
    if(m_jobWindows.size()>1)return;
    m_jobsToken=QUuid::createUuid().toString(QUuid::WithoutBraces);
    m_jobsRenew.start();
    connectJobs();
}

void PanelData::connectJobs(){
    if(m_jobsToken.isEmpty())return;
    auto call=QDBusMessage::createMethodCall("org.kde.plasmashell","/PlasmaShell","org.kde.PlasmaShell","evaluateScript");
    call<<QStringLiteral(R"(const ds=desktops(),id='org.lumen.jobs';
        print(ds.some(d=>d.widgets().some(w=>w.type===id)) || !!(ds.length && ds[0].addWidget(id)));)");
    const QString token=m_jobsToken;
    auto watcher=new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(call,2500),this);
    connect(watcher,&QDBusPendingCallWatcher::finished,this,[this,watcher,token]{
        const QDBusPendingReply<QString> reply=*watcher;watcher->deleteLater();
        if(m_jobsToken!=token)return;
        if(!reply.isError() && reply.value().trimmed()=="true")emit JobControl(token,"watch",{});
    });
    QTimer::singleShot(3500,this,[this,token]{
        if(m_jobsToken==token && !m_desktopJobs.contains("rows")){
            m_desktopJobs={{"unavailable",true}};emit desktopJobsChanged();
        }
    });
}

bool PanelData::fromPlasma() const{
    if(!calledFromDBus())return false;
    const auto owner=connection().interface()->serviceOwner("org.kde.plasmashell");
    return owner.isValid() && owner.value()==message().service();
}

void PanelData::JobsHostReady(){
    if(!m_jobsToken.isEmpty() && fromPlasma())emit JobControl(m_jobsToken,"watch",{});
}

void PanelData::SetDesktopJobs(const QString &token,const QString &packet){
    if(token.isEmpty() || token!=m_jobsToken || packet.size()>65536 || !fromPlasma())return;
    const auto obj=QJsonDocument::fromJson(packet.toUtf8()).object();
    const auto rows=obj.value("rows").toArray();
    const int count=obj.value("count").toInt(-1);
    if(!obj.value("rows").isArray() || rows.size()>50 || count<rows.size())return;
    m_desktopJobs={{"rows",rows.toVariantList()},{"count",count}};emit desktopJobsChanged();
}

void PanelData::jobAction(const QString &action,const QString &id){
    if(m_jobsToken.isEmpty() || id.isEmpty() || id.size()>150)return;
    for(const auto &value:m_desktopJobs.value("rows").toList()){
        const auto row=value.toMap();
        if(row.value("id").toString()!=id)continue;
        const bool paused=row.value("paused").toBool();
        if((action=="cancel" && row.value("canCancel").toBool()) ||
           (row.value("canPause").toBool() && ((action=="pause" && !paused) || (action=="resume" && paused))))
            emit JobControl(m_jobsToken,action,id);
        return;
    }
}

bool PanelData::openClipboard(bool enable){
    if(!m_clipboardNonce.isEmpty())return false;
    const QString nonce=QUuid::createUuid().toString(QUuid::WithoutBraces);
    m_clipboardNonce=nonce;
    QJsonObject colors;
    const auto palette=m_snapshot.value("palette").toMap();
    for(const auto &role:{"window","text","base","accent","onAccent","muted"}){
        const QColor color(palette.value(role).toString());
        if(color.isValid())colors.insert(role,color.name());
    }
    const QJsonObject options{{"nonce",nonce},{"time",QDateTime::currentMSecsSinceEpoch()},
        {"language",m_snapshot.value("language").toString()},{"colors",colors}};
    const auto literal=QString::fromUtf8(QJsonDocument(options).toJson(QJsonDocument::Compact));
    const auto script=QStringLiteral(R"JS(
        const id='org.lumen.clipboard', screens=desktops();
        function openHistory(){
            let widget;
            for(const desktop of screens){
                widget=desktop.widgets().find(w=>w.type===id);
                if(widget)break;
            }
            if(!widget && !%1)return 'setup';
            if(!widget)widget=screens[0].addWidget(id);
            if(!widget)return 'error';
            widget.currentConfigGroup=['General'];
            if(String(widget.readConfig('enabledByUser',false))!=='true' && !%1)return 'setup';
            if(%1)widget.writeConfig('enabledByUser',true);
            widget.writeConfig('openRequest',JSON.stringify(%2));
            widget.reloadConfig();
            return 'requested';
        }
        print(openHistory());
    )JS").arg(enable?"true":"false",literal);
    auto call=QDBusMessage::createMethodCall("org.kde.plasmashell","/PlasmaShell","org.kde.PlasmaShell","evaluateScript");
    call.setAutoStartService(false);
    call<<script;
    auto watcher=new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(call,2500),this);
    connect(watcher,&QDBusPendingCallWatcher::finished,this,[this,watcher,nonce]{
        const QDBusPendingReply<QString> reply=*watcher;watcher->deleteLater();
        if(m_clipboardNonce!=nonce)return;
        const auto state=reply.isError()?QStringLiteral("error"):reply.value().trimmed();
        if(state=="requested")return;
        // A separately running Klipper can own the clipboard even without a Lumen widget.
        // Only address the existing owner. Opening its menu needs no history data.
        auto bus=QDBusConnection::sessionBus();
        const auto manager=standaloneClipboardOwner(bus);
        if(!manager.isEmpty()){
            auto show=QDBusMessage::createMethodCall(manager,"/klipper","org.kde.klipper.klipper","showKlipperPopupMenu");
            auto pending=new QDBusPendingCallWatcher(bus.asyncCall(show,1500),this);
            connect(pending,&QDBusPendingCallWatcher::finished,this,[this,pending,nonce]{
                const QDBusPendingReply<> result=*pending;
                pending->deleteLater();
                if(m_clipboardNonce!=nonce)return;
                m_clipboardNonce.clear();
                emit clipboardResult(result.isError()?"error":"external");
            });
            return;
        }
        m_clipboardNonce.clear();
        emit clipboardResult(state=="setup"?"setup":"error");
    });
    QTimer::singleShot(4500,this,[this,nonce]{
        if(m_clipboardNonce==nonce){m_clipboardNonce.clear();emit clipboardResult("error");}
    });
    return true;
}

void PanelData::ClipboardOpened(const QString &nonce,const QString &state){
    if(nonce.isEmpty() || nonce!=m_clipboardNonce || !calledFromDBus())return;
    const auto owner=connection().interface()->serviceOwner("org.kde.plasmashell");
    if(!owner.isValid() || message().service()!=owner.value())return;
    m_clipboardNonce.clear();emit clipboardResult(state=="open" || state=="external" ? state : "error");
}

void PanelData::noticeCommand(const QString &action,const QString &key){
    if(action!="preview" && action!="stop" && action!="read" && action!="open")return;
    static const QRegularExpression identity("^(system:[0-9]{1,20}|lumen:[a-f0-9]{64})$");
    if(!key.isEmpty() && !identity.match(key).hasMatch())return;
    // The same Plasma applet owns the full center. Only a command and opaque
    // identity reach its existing request channel; notice text stays in memory.
    const QJsonObject request{{"action",action},{"key",key},{"nonce",QUuid::createUuid().toString(QUuid::WithoutBraces)}};
    const auto literal=QString::fromUtf8(QJsonDocument(request).toJson(QJsonDocument::Compact));
    const QString script=QStringLiteral(
        "print(desktops().some(d=>d.widgets().some(w=>{if(w.type!=='org.lumen.notificationhost')return false;"
        "w.currentConfigGroup=['General'];if(String(w.readConfig('presenterEnabled',false))!=='true' || Number(w.readConfig('previewProtocol',0))!==1)return false;"
        "w.writeConfig('notificationRequest','topbar:'+JSON.stringify(%1));w.reloadConfig();return true;})));").arg(literal);
    auto call=QDBusMessage::createMethodCall("org.kde.plasmashell","/PlasmaShell","org.kde.PlasmaShell","evaluateScript");
    call<<script;
    const auto pending=QDBusConnection::sessionBus().asyncCall(call);
    if(action!="preview")return;
    auto watcher=new QDBusPendingCallWatcher(pending,this);
    connect(watcher,&QDBusPendingCallWatcher::finished,this,[this,watcher]{
        QDBusPendingReply<QString> result=*watcher;
        if(!m_noticeWindows.isEmpty() && (result.isError() || result.value().trimmed()!="true")){
            m_noticePreview={{"unavailable",true}};emit noticePreviewChanged();
        }
        watcher->deleteLater();
    });
}

void PanelData::watchNotices(QQuickWindow *window,bool visible){
    if(!window)return;
    if(visible && !m_noticeWindows.contains(window)){
        if(m_noticeWindows.isEmpty())clearNoticePreview();
        m_noticeWindows.insert(window,connect(window,&QObject::destroyed,this,[this,window]{watchNotices(window,false);}));
        noticeCommand("preview");
    }else if(!visible && m_noticeWindows.contains(window)){
        disconnect(m_noticeWindows.take(window));
        if(m_noticeWindows.isEmpty()){noticeCommand("stop");clearNoticePreview();}
    }
}

void PanelData::clearNoticePreview(){
    if(!m_noticePreview.isEmpty()){m_noticePreview.clear();emit noticePreviewChanged();}
}

void PanelData::SetNoticePreview(const QString &json){
    // Only the session's actual Plasma presenter can supply notification text.
    if(m_noticeWindows.isEmpty() || !calledFromDBus() || json.size()>32768)return;
    const auto owner=connection().interface()->serviceOwner("org.kde.plasmashell");
    if(!owner.isValid() || message().service()!=owner.value())return;
    const auto object=QJsonDocument::fromJson(json.toUtf8()).object();
    if(!object.value("items").isArray() || object.value("items").toArray().size()>8)return;
    const auto preview=object.toVariantMap();
    if(m_noticePreview!=preview){m_noticePreview=preview;emit noticePreviewChanged();}
}

void PanelData::finishControl(QProcess *command){
    if(m_control!=command)return;
    m_control.clear();
    const auto deferred=std::exchange(m_deferredInspections,{});
    emit controlBusyChanged();
    for(const auto &topic:deferred)inspect(topic);
    refresh();
}

void PanelData::runHelper(const QStringList &arguments,const QString &action,int value,const QByteArray &input){
    const bool topicAction=arguments.value(0)=="--system-topic";
    const QString topic=topicAction?arguments.value(1):QString();
    const bool inspecting=topicAction && arguments.size()==2;
    const bool mutating=action=="volume" || action=="brightness" || action=="mute" || (topicAction && !inspecting);
    if(mutating && controlBusy())return;
    if(m_helper.isEmpty()){actionError(action,tr("Lumen ist nicht vollständig installiert."));return;}
    if(!m_actionError.isEmpty()){m_actionError.clear();emit errorChanged();}
    if(mutating && m_read.state()!=QProcess::NotRunning){m_ignoreRead=true;m_timeout.stop();m_read.kill();}
    auto command=new QProcess(this);auto timeout=new QTimer(command);timeout->setSingleShot(true);timeout->setInterval(topicAction?60000:action.startsWith("note:")?45000:15000);
    if(inspecting){
        const auto language=m_snapshot.value("language").toString();
        if(language=="de" || language=="en"){
            auto environment=QProcessEnvironment::systemEnvironment();
            environment.insert("LUMEN_LANGUAGE",language);command->setProcessEnvironment(environment);
        }
    }
    if(inspecting)m_inspections.insert(topic,command);
    if(mutating){
        m_control=command;
        m_detailAge.clear();
        m_deferredInspections.unite(m_menuReads.invalidate());
        // A read started before a write may arrive after its newer result.
        for(auto i=m_inspections.cbegin();i!=m_inspections.cend();++i){
            m_deferredInspections.insert(i.key());i.value()->kill();
        }
        m_inspections.clear();
        emit controlBusyChanged();
    }
    connect(timeout,&QTimer::timeout,command,[command]{command->setProperty("timedOut",true);command->kill();});
    connect(command,&QProcess::readyReadStandardError,command,[command]{command->readAllStandardError();});
    connect(command,&QProcess::readyReadStandardOutput,command,[command]{if(command->bytesAvailable()>1024*1024)command->kill();});
    connect(command,&QProcess::errorOccurred,this,[this,command,timeout,action,inspecting,topic](QProcess::ProcessError error){
        if(error!=QProcess::FailedToStart)return;
        timeout->stop();command->deleteLater();
        if(inspecting && m_inspections.value(topic)!=command)return;
        if(inspecting)m_inspections.remove(topic);
        actionError(action,tr("Die Aktion konnte nicht gestartet werden."));finishControl(command);
    });
    connect(command,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),this,[this,command,timeout,action,value,mutating,topicAction,inspecting,topic](int code,QProcess::ExitStatus status){
        timeout->stop();command->deleteLater();
        if(inspecting && m_inspections.value(topic)!=command)return;
        if(inspecting)m_inspections.remove(topic);
        const auto bytes=command->readAllStandardOutput();QJsonParseError error;
        const auto result=QJsonDocument::fromJson(bytes,&error);QString failure;
        if(command->property("timedOut").toBool())failure=tr("Die Systemaktion wurde nicht bestätigt. Bitte den Status prüfen.");
        else if(code || status!=QProcess::NormalExit || bytes.size()>1024*1024 || error.error!=QJsonParseError::NoError || !result.isObject() || !result["error"].isString())failure=tr("Ungültige Systemdaten.");
        else failure=result["error"].toString().left(200);
        if(failure.isEmpty() && mutating && !topicAction && !result["system"].isObject())failure=tr("Ungültige Systemdaten.");
        if(failure.isEmpty() && topicAction && (!result["details"].isObject() || result["topic"].toString()!=action.section(':',0,0)))failure=tr("Ungültige Systemdaten.");
        if(failure.isEmpty() && action.startsWith("note:") && !result["note"].isObject())failure=tr("Ungültige Notes-Auswahl.");
        if(!failure.isEmpty())actionError(action,failure);
        else{
            if(action.startsWith("note:"))emit noteAttached(action,result["note"].toObject().toVariantMap());
            if(topicAction){
                updateDetails(topic,result["details"].toObject().toVariantMap());
            }
            else if(mutating){m_snapshot["system"]=result["system"].toObject().toVariantMap();emit changed();}
            emit controlFinished(action,value);
        }
        finishControl(command);
    });
    command->start(m_helper,arguments);timeout->start();
    if(!input.isEmpty()){command->write(input);command->closeWriteChannel();}
}

void PanelData::context(const QString &app,const QString &title,int pid){
    if((app=="Lumen Reader" || app=="Reader") && pid>1){start({"--topbar-reader",QString::number(pid)});return;}
    static const QStringList browsers={"Chromium","Google Chrome","Brave","Mozilla Firefox","Microsoft Edge","Vivaldi"};
    if(browsers.contains(app) && title.size()<=4000){const auto data=QJsonDocument(QJsonObject{{"title",title},{"app",app}}).toJson(QJsonDocument::Compact).toBase64();start({"--topbar-page",QString::fromLatin1(data)});}
}
void PanelData::readLayout(){
    QSettings settings("Lumen","Assistant");settings.sync();
    auto value=settings.value("topbar/layout","classic").toString();
    if(!QStringList{"classic","band","deck","context"}.contains(value))value="classic";
    if(value!=m_layout){m_layout=value;emit layoutChanged();}
    const QFileInfo file(settings.fileName());
    // QSettings replaces files atomically; watch the directory and re-arm the file watch.
    for(const auto &path:{file.absoluteFilePath(),file.absolutePath(),QFileInfo(file.absolutePath()).absolutePath()})
        if(QFileInfo::exists(path) && !m_settingsWatcher.files().contains(path) && !m_settingsWatcher.directories().contains(path))m_settingsWatcher.addPath(path);
}
qint64 PanelData::processId() const{return QCoreApplication::applicationPid();}
void PanelData::inputMask(QQuickWindow *window,const QVariantList &rectangles,bool popupOpen){
    if(!window)return;
    QRegion mask;
    for(const auto &value:rectangles){const auto r=value.toRect();if(r.isValid())mask+=r;}
    // Popups opened with Meta need keyboard focus without a preceding pointer event.
    // Release the layer's keyboard grab before activating a detached normal window.
    auto layer=LayerShellQt::Window::get(window);
    const auto zone=window->property("barSize").toInt();
    const auto keyboard=window->property("yieldingConversation").toBool()
        ?LayerShellQt::Window::KeyboardInteractivityNone:popupOpen
        ?LayerShellQt::Window::KeyboardInteractivityExclusive:LayerShellQt::Window::KeyboardInteractivityOnDemand;
    // Keep the transparent area outside the panel sharp and fully clickable through.
    QRegion blurRegion;
    if (window->property("wantsFrost").toBool() && !rectangles.isEmpty() &&
        KWindowEffects::isEffectAvailable(KWindowEffects::BlurBehind)) {
        const int radius = window->property("frostRadius").toInt();
        for (qsizetype i = 0; i < rectangles.size(); ++i) {
            const auto bounds = rectangles[i].toRect().intersected(QRect(QPoint(), window->size()));
            if (bounds.isEmpty()) continue;
            if (i == 0 && !window->property("classic").toBool()) {
                blurRegion += bounds;
            } else {
                QPainterPath shape;
                const int corners = i == 0 ? radius : std::max(0, radius - 7);
                shape.addRoundedRect(bounds, corners, corners);
                blurRegion += QRegion(shape.toFillPolygon().toPolygon());
            }
        }
    }
    if (window->property("_lumenBlurRegion").value<QRegion>() != blurRegion) {
        KWindowEffects::enableBlurBehind(window, !blurRegion.isEmpty(), blurRegion);
        window->setProperty("_lumenBlurRegion", blurRegion);
        window->setProperty("frostedBackdrop", !blurRegion.isEmpty());
    }
    if(window->mask()==mask && layer->exclusionZone()==zone && layer->keyboardInteractivity()==keyboard)return;
    window->setMask(mask);
    layer->setExclusiveZone(zone);
    layer->setKeyboardInteractivity(keyboard);
    // Wayland applies input regions on the next surface commit, even if no pixels changed.
    window->update();
}
void PanelData::ShowApps(){auto screen=QGuiApplication::screenAt(QCursor::pos());if(!screen)screen=QGuiApplication::primaryScreen();if(screen)emit showAppsRequested(screen->name());}
void PanelData::ShowClipboard(){
    auto *screen=QGuiApplication::screenAt(QCursor::pos());
    if(!screen)screen=QGuiApplication::primaryScreen();
    if(screen)emit showClipboardRequested(screen->name());
}

uint PanelData::checkPowerOptions()
{
    const auto request = ++m_powerCheck;
    auto message = QDBusMessage::createMethodCall("org.freedesktop.login1", "/org/freedesktop/login1",
        "org.freedesktop.DBus.Properties", "GetAll");
    message << QStringLiteral("org.freedesktop.login1.Manager");
    auto watcher = new QDBusPendingCallWatcher(QDBusConnection::systemBus().asyncCall(message, 1200), this);
    connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher, request] {
        const QDBusPendingReply<QVariantMap> reply = *watcher;
        watcher->deleteLater();
        const auto values = reply.value();
        bool haveBootMenu = false;
        const auto bootMenu = values.value("RebootToBootLoaderMenu").toULongLong(&haveBootMenu);
        // The full system chooser handles offline updates, configured boot targets and inhibitors.
        const bool systemOptions = reply.isError() || !haveBootMenu
            || !values.contains("BlockInhibited") || !values.contains("RebootToFirmwareSetup") || !values.contains("RebootToBootLoaderEntry")
            || values.value("RebootToFirmwareSetup").toBool()
            || bootMenu != std::numeric_limits<qulonglong>::max()
            || !values.value("RebootToBootLoaderEntry").toString().isEmpty()
            || values.value("BlockInhibited").toString().split(':').contains("shutdown")
            || QFileInfo("/system-update").isSymLink() || QFileInfo("/etc/system-update").isSymLink();
        emit powerOptionsChecked(request, systemOptions);
    });
    return request;
}

QVariantList PanelData::players() const{
    QVariantList result;
    for(const auto &player:m_players)if(player["playing"].toBool())result.append(player);
    for(const auto &player:m_players)if(!player["playing"].toBool())result.append(player);
    return result;
}
QString PanelData::currentPlayer() const{
    if(m_players.contains(m_chosenPlayer))return m_chosenPlayer;
    for(const auto &service:m_recentPlayback)
        if(m_players.value(service).value("playing").toBool())return service;
    for(auto it=m_players.cbegin();it!=m_players.cend();++it)
        if(it.value().value("playing").toBool())return it.key();
    if(!m_recentPlayback.isEmpty())return m_recentPlayback.first();
    return m_players.isEmpty()?QString():m_players.firstKey();
}
void PanelData::selectPlayer(const QString &service){
    if(m_players.contains(service) && m_chosenPlayer!=service){m_chosenPlayer=service;emit currentPlayerChanged();}
}
void PanelData::forgetPlayer(const QString &service){
    m_recentPlayback.removeAll(service);
    m_playerOwners.remove(service);
    if(m_chosenPlayer==service)m_chosenPlayer.clear();
    if(m_players.remove(service))emit playersChanged();
}
void PanelData::mediaPropertiesChanged(const QString &interface,const QVariantMap &changed,const QStringList &invalidated){
    if(interface!="org.mpris.MediaPlayer2.Player")return;
    static const QStringList watched={"PlaybackStatus","Metadata","CanControl","CanPlay","CanPause","CanGoNext","CanGoPrevious","CanSeek"};
    for(const auto &property:watched){
        if(changed.contains(property) || invalidated.contains(property)){
            QTimer::singleShot(0,this,&PanelData::refreshMedia);
            return;
        }
    }
}
void PanelData::mediaOwnerChanged(const QString &name,const QString &,const QString &newOwner){
    if(name=="org.kde.plasmashell")clearNoticePreview();
    if(!name.startsWith("org.mpris.MediaPlayer2."))return;
    ++m_playerEpochs[name];
    forgetPlayer(name);
    if(!newOwner.isEmpty())m_playerOwners[name]=newOwner;
    QTimer::singleShot(0,this,&PanelData::refreshMedia);
}
void PanelData::finishMediaScan(){
    if(m_mediaAgain && !m_mediaScanning && m_pendingPlayers.isEmpty()){
        m_mediaAgain=false;
        QTimer::singleShot(0,this,&PanelData::refreshMedia);
    }
}
void PanelData::refreshMedia(){
    if(m_mediaScanning || !m_pendingPlayers.isEmpty()){m_mediaAgain=true;return;}
    m_mediaScanning=true;
    const auto bus=QDBusConnection::sessionBus();
    const auto message=QDBusMessage::createMethodCall("org.freedesktop.DBus","/org/freedesktop/DBus","org.freedesktop.DBus","ListNames");
    auto list=new QDBusPendingCallWatcher(bus.asyncCall(message,1000),this);
    connect(list,&QDBusPendingCallWatcher::finished,this,[this,list,bus]{
    m_mediaScanning=false;const QDBusPendingReply<QStringList> names=*list;list->deleteLater();
    if(!names.isValid()){finishMediaScan();return;}
    QSet<QString> live;
    for(const auto &name:names.value())if(name.startsWith("org.mpris.MediaPlayer2."))live.insert(name);
    for(const auto &name:m_players.keys())if(!live.contains(name))forgetPlayer(name);
    for(const auto &name:live){
        m_pendingPlayers.insert(name);
        const auto epoch=m_playerEpochs.value(name);
        const auto owner=m_playerOwners.value(name);
        if(!owner.isEmpty()){readPlayer(name,owner,epoch);continue;}
        // Existing players can predate this process and its NameOwnerChanged subscription.
        auto lookup=QDBusMessage::createMethodCall("org.freedesktop.DBus","/org/freedesktop/DBus","org.freedesktop.DBus","GetNameOwner");
        lookup.setArguments({name});
        auto watcher=new QDBusPendingCallWatcher(bus.asyncCall(lookup,1000),this);
        connect(watcher,&QDBusPendingCallWatcher::finished,this,[this,watcher,name,epoch]{
            const QDBusPendingReply<QString> reply=*watcher;watcher->deleteLater();
            if(epoch!=m_playerEpochs.value(name) || !reply.isValid()){
                m_pendingPlayers.remove(name);
                finishMediaScan();
                return;
            }
            m_playerOwners[name]=reply.value();
            readPlayer(name,reply.value(),epoch);
        });
    }
    finishMediaScan();
    });
}
void PanelData::readPlayer(const QString &name,const QString &owner,quint64 epoch){
    auto message=QDBusMessage::createMethodCall(owner,"/org/mpris/MediaPlayer2","org.freedesktop.DBus.Properties","GetAll");
    message.setAutoStartService(false);
    message.setArguments({"org.mpris.MediaPlayer2.Player"});
    auto watcher=new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(message,1000),this);
    connect(watcher,&QDBusPendingCallWatcher::finished,this,[this,watcher,name,epoch]{
        const QDBusPendingReply<QVariantMap> reply=*watcher;m_pendingPlayers.remove(name);
        // A reply from the old owner must never resurrect a closed/replaced player.
        if(epoch!=m_playerEpochs.value(name)){watcher->deleteLater();finishMediaScan();return;}
        if(reply.isValid()){
            const auto props=reply.value();const auto metadata=mediaMap(props.value("Metadata"));
            const auto artist=mediaArtist(metadata.value("xesam:artist"));
            const QVariantMap player={{"id",name},{"app",name.mid(23).section('.',0,0)},
                {"title",metadata.value("xesam:title").toString().left(300)},{"artist",artist.left(300)},
                {"playing",props.value("PlaybackStatus")=="Playing"},{"control",props.value("CanControl").toBool()},
                {"seek",props.value("CanSeek").toBool()},{"next",props.value("CanGoNext").toBool()},{"previous",props.value("CanGoPrevious").toBool()},
                {"play",props.value("CanPlay").toBool()},{"pause",props.value("CanPause").toBool()}};
            const auto previous=m_players.constFind(name);
            if(previous!=m_players.cend() && previous->value("playing")!=player.value("playing")){
                if(player.value("playing").toBool()){
                    m_recentPlayback.removeAll(name);
                    m_recentPlayback.prepend(name);
                }else if(!m_recentPlayback.contains(name))m_recentPlayback.append(name);
            }
            if(m_players.value(name)!=player){m_players[name]=player;emit playersChanged();}
        }else forgetPlayer(name);
        watcher->deleteLater();
        finishMediaScan();
    });
}
void PanelData::mediaAction(const QString &service,const QString &action){
    const auto player=m_players.value(service);
    const auto owner=m_playerOwners.value(service);
    if(!player.value("control").toBool() || !owner.startsWith(':'))return;
    QString method=action;
    QVariantList arguments;
    if(action=="Next" || action=="Previous"){
        if(!player.value(action.toLower()).toBool())return;
    }else if(action=="Pause"){
        if(!player.value("pause").toBool() || !player.value("playing").toBool())return;
    }else if(action=="PlayPause"){
        if(!player.value(player.value("playing").toBool()?"pause":"play").toBool())return;
        if(!player.value("pause").toBool())method="Play";
    }else if(action=="SeekForward" || action=="SeekBackward"){
        if(!player.value("seek").toBool())return;
        method="Seek";
        arguments.append(QVariant::fromValue<qlonglong>(action=="SeekForward"?5000000:-5000000));
    }else if(action!="Stop")return;
    // An application can reuse its well-known name after a restart. Address only the observed instance.
    auto message=QDBusMessage::createMethodCall(owner,"/org/mpris/MediaPlayer2","org.mpris.MediaPlayer2.Player",method);
    message.setArguments(arguments);
    message.setAutoStartService(false);
    auto watcher=new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(message,2000),this);
    connect(watcher,&QDBusPendingCallWatcher::finished,this,[this,watcher,method]{
        const QDBusPendingReply<> reply=*watcher;
        if(reply.isError())fail(tr("Der Medienplayer hat die Aktion nicht bestätigt."));
        watcher->deleteLater();
        if(method!="Seek" || reply.isError())refreshMedia();
    });
}
