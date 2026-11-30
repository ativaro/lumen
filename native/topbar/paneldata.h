// SPDX-License-Identifier: MIT
#pragma once
#include <QObject>
#include <QDBusContext>
#include <QElapsedTimer>
#include <QProcess>
#include <QPointer>
#include <QVariantMap>
#include <QTimer>
#include <QFileSystemWatcher>
#include <QMap>
#include <QSet>
#include <memory>
#include "conversation.h"
#include "menureads.h"
#include "desktopprogress.h"

class QQuickWindow;
class QQuickItem;
class QLabel;
class PanelData:public QObject, public QDBusContext {
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface","org.lumen.Topbar")
    Q_PROPERTY(QVariantMap snapshot READ snapshot NOTIFY changed)
    Q_PROPERTY(QString error READ error NOTIFY errorChanged)
    Q_PROPERTY(bool controlBusy READ controlBusy NOTIFY controlBusyChanged)
    Q_PROPERTY(QString layout READ layout NOTIFY layoutChanged)
    Q_PROPERTY(QVariantMap noticePreview READ noticePreview NOTIFY noticePreviewChanged)
    Q_PROPERTY(DesktopProgress* applicationProgress READ applicationProgress CONSTANT)
    Q_PROPERTY(QVariantMap desktopJobs READ desktopJobs NOTIFY desktopJobsChanged)
    Q_PROPERTY(QVariantMap details READ details NOTIFY detailsChanged)
    Q_PROPERTY(QString currentPlayer READ currentPlayer NOTIFY currentPlayerChanged)
    Q_PROPERTY(QVariantList players READ players NOTIFY playersChanged)
    Q_PROPERTY(QStringList pinnedApps READ pinnedApps WRITE setPinnedApps NOTIFY pinnedAppsChanged)
    Q_PROPERTY(QString userName READ userName CONSTANT)
    Q_PROPERTY(Conversation* conversation READ conversation CONSTANT)
    Q_PROPERTY(qint64 processId READ processId CONSTANT)
public:
    explicit PanelData(QObject *parent=nullptr);
    ~PanelData() override;
    QVariantMap snapshot() const {return m_snapshot;}
    QString error() const {return m_actionError.isEmpty()?m_error:m_actionError;}
    bool controlBusy() const {return !m_control.isNull();}
    QString layout() const {return m_layout;}
    DesktopProgress *applicationProgress() {return &m_applicationProgress;}
    QVariantMap desktopJobs() const {return m_desktopJobs;}
    QVariantMap details() const {return m_details;}
    QVariantList players() const;
    QString currentPlayer() const;
    Q_INVOKABLE void selectPlayer(const QString &service);
    QStringList pinnedApps() const;
    void setPinnedApps(QStringList apps);
    QString userName() const;
    Conversation *conversation() const {return m_conversation;}
    qint64 processId() const;
    Q_INVOKABLE void mediaAction(const QString &service,const QString &action);
    Q_INVOKABLE void inspect(const QString &topic);
    Q_INVOKABLE void systemAction(const QString &topic,const QString &action,const QString &target={},int value=0);
    QVariantMap noticePreview() const {return m_noticePreview;}
    Q_INVOKABLE void noticeCommand(const QString &action,const QString &key={});
    Q_INVOKABLE void watchJobs(QQuickWindow *window,bool show);
    Q_INVOKABLE void jobAction(const QString &action,const QString &id);
    Q_INVOKABLE void connectJobs();
    Q_INVOKABLE bool openClipboard(bool enable);
    Q_INVOKABLE void watchNotices(QQuickWindow *window,bool visible);
    Q_INVOKABLE void refresh();
    Q_INVOKABLE uint checkPowerOptions();
    Q_INVOKABLE void launch(const QString &action,const QString &value={});
    Q_INVOKABLE bool launchDesktop(const QString &desktopId);
    Q_INVOKABLE void control(const QString &action,int value=0);
    Q_INVOKABLE QString ask(const QString &prompt,const QVariantMap &note={});
    Q_INVOKABLE QString attachNote(int pid);
    Q_INVOKABLE void tooltip(QQuickItem *anchor,const QString &text);
    Q_INVOKABLE void context(const QString &app,const QString &title,int pid);
    Q_INVOKABLE void inputMask(QQuickWindow *window,const QVariantList &rectangles,bool popupOpen=false);
public slots:
    Q_SCRIPTABLE void ShowApps();
    Q_SCRIPTABLE void ShowClipboard();
    Q_SCRIPTABLE void JobsHostReady();
    Q_SCRIPTABLE void SetDesktopJobs(const QString &token,const QString &packet);
    Q_SCRIPTABLE void ClipboardOpened(const QString &nonce,const QString &state);
    Q_SCRIPTABLE void SetNoticePreview(const QString &json);
    void refreshMedia();
    void mediaPropertiesChanged(const QString &interface,const QVariantMap &changed,const QStringList &invalidated);
    void mediaOwnerChanged(const QString &name,const QString &oldOwner,const QString &newOwner);
signals:
    Q_SCRIPTABLE void JobControl(const QString &token,const QString &action,const QString &id);
    void powerOptionsChecked(uint request, bool systemOptions);
    void desktopJobsChanged();
    void clipboardResult(const QString &state);
    void noticePreviewChanged();
    void pinnedAppsChanged();
    void playersChanged();
    void currentPlayerChanged();
    void controlBusyChanged();
    void controlFinished(const QString &action,int value);
    void controlFailed(const QString &action);
    void changed();
    void errorChanged();
    void showAppsRequested(const QString &screen);
    void showClipboardRequested(const QString &screen);
    void layoutChanged();
    void detailsChanged();
    void noteAttached(const QString &action,const QVariantMap &note);
private:
    uint m_powerCheck = 0;
    DesktopProgress m_applicationProgress;
    bool fromPlasma() const;
    QString m_jobsToken;
    QTimer m_jobsRenew;
    QMap<QQuickWindow*,QMetaObject::Connection> m_jobWindows;
    QVariantMap m_desktopJobs;
    QString m_clipboardNonce;
    void runHelper(const QStringList &arguments,const QString &action,int value=0,const QByteArray &input={});
    void start(const QStringList &arguments);
    void startApp(const QString &name,const QStringList &arguments,const QStringList &helperArguments);
    void fail(const QString &message);
    void actionError(const QString &action,const QString &message);
    void applyPalette(const QVariantMap &colors);
    void readLayout();
    void watchTasks();
    QFileSystemWatcher m_settingsWatcher;
    QFileSystemWatcher m_taskWatcher;
    QTimer m_taskRefresh;
    QString m_taskDirectory;
    QString m_layout="classic";
    QPointer<QQuickItem> m_tooltipOwner;
    std::unique_ptr<QLabel> m_tooltip;
    QMetaObject::Connection m_tooltipDestroyed;
    QString m_helper;
    Conversation *m_conversation=nullptr;
    void updateDetails(const QString &topic,const QVariantMap &details);
    MenuReads m_menuReads;
    QProcess m_read;
    QPointer<QProcess> m_control;
    QHash<QString,QProcess*> m_inspections;
    QHash<QString,QElapsedTimer> m_detailAge;
    QSet<QString> m_deferredInspections;
    void finishControl(QProcess *command);
    bool m_ignoreRead=false;
    QTimer m_timeout,m_poll;
    QHash<QQuickWindow*,QMetaObject::Connection> m_noticeWindows;
    QVariantMap m_noticePreview;
    void clearNoticePreview();
    QVariantMap m_snapshot;
    QVariantMap m_details;
    QString m_error,m_actionError;
    QMap<QString,QVariantMap> m_players;
    QString m_chosenPlayer;
    QStringList m_recentPlayback;
    QHash<QString,QString> m_playerOwners;
    void finishMediaScan();
    void readPlayer(const QString &name,const QString &owner,quint64 epoch);
    void forgetPlayer(const QString &service);
    QSet<QString> m_pendingPlayers;
    QMap<QString,quint64> m_playerEpochs;
    bool m_mediaScanning=false,m_mediaAgain=false;
};
