// SPDX-License-Identifier: MIT
#include "desktopprogress.h"
#include <QDBusConnection>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <QRegularExpression>
#include <cmath>

DesktopProgress::DesktopProgress(QObject *parent):QObject(parent){
    auto bus=QDBusConnection::sessionBus();
    m_notify.setSingleShot(true);
    m_notify.setInterval(100);
    connect(&m_notify,&QTimer::timeout,this,&DesktopProgress::changed);
    m_owners.setConnection(bus);
    m_owners.setWatchMode(QDBusServiceWatcher::WatchForUnregistration);
    connect(&m_owners,&QDBusServiceWatcher::serviceUnregistered,this,[this](const QString &name){
        m_senders.remove(name);
        m_owners.removeWatchedService(name);
        if(!m_notify.isActive())m_notify.start();
    });
    bus.connect({},{},"com.canonical.Unity.LauncherEntry","Update",this,
        SLOT(update(QString,QVariantMap,QDBusMessage)));
}

void DesktopProgress::update(const QString &uri,const QVariantMap &properties,const QDBusMessage &message){
    if(!properties.contains("progress-visible") && !properties.contains("progress"))return;
    static const QRegularExpression valid("^application://([A-Za-z0-9][A-Za-z0-9_.+-]{0,180})$");
    const auto match=valid.match(uri);
    if(!match.hasMatch())return;
    QString app=match.captured(1);
    if(app.endsWith(".desktop"))app.chop(8);
    const auto sender=message.service();
    if(!sender.startsWith(':') || app.isEmpty())return;
    auto group=m_senders.find(sender);
    const bool exists=group!=m_senders.end() && group->contains(app);
    const auto visibility=properties.value("progress-visible");
    if(visibility.isValid() && visibility.metaType().id()!=QMetaType::Bool)return;
    if(visibility.isValid() && !visibility.toBool()){
        if(!exists)return;
        group->remove(app);
        if(group->isEmpty()){m_senders.erase(group);m_owners.removeWatchedService(sender);}
    }else{
        if(!exists){
            if(!visibility.toBool() || (group==m_senders.end() && m_senders.size()>=64) ||
                (group!=m_senders.end() && group->size()>=16))return;
            if(group==m_senders.end()){
                m_owners.addWatchedService(sender);
                // The producer may have already exited before the watch was installed.
                auto bus=QDBusConnection::sessionBus();
                auto check=QDBusMessage::createMethodCall("org.freedesktop.DBus","/org/freedesktop/DBus",
                    "org.freedesktop.DBus","NameHasOwner");
                check << sender;
                auto pending=new QDBusPendingCallWatcher(bus.asyncCall(check),this);
                connect(pending,&QDBusPendingCallWatcher::finished,this,[this,pending,sender]{
                    QDBusPendingReply<bool> reply=*pending;
                    pending->deleteLater();
                    if(!reply.isError() && !reply.value() && m_senders.remove(sender)){
                        m_owners.removeWatchedService(sender);
                        if(!m_notify.isActive())m_notify.start();
                    }
                });
            }
        }
        auto &entry=m_senders[sender][app];
        entry.app=app;
        // Plasma broadcasts these aggregate indicators alongside its detailed jobs.
        // The marker affects presentation only and never grants control over a job.
        if(properties.contains("proxied-for"))entry.fromJobs=properties.value("proxied-for").toString()=="kuiserver";
        if(properties.contains("progress")){
            bool ok=false;
            const double value=properties.value("progress").toDouble(&ok);
            const int percent=ok && std::isfinite(value) && value>=0 && value<=1 ? qRound(100*value) : -1;
            if(exists && entry.percent==percent && !properties.contains("proxied-for"))return;
            entry.percent=percent;
        }
    }
    if(!m_notify.isActive())m_notify.start();
}

QVariantList DesktopProgress::entries() const{
    QVariantList result;
    for(auto group=m_senders.cbegin();group!=m_senders.cend();++group){
        for(const auto &entry:group.value()){
            result.append(QVariantMap{{"app",entry.app},{"percent",entry.percent},{"fromJobs",entry.fromJobs},
                {"key",group.key()+"/"+entry.app}});
        }
    }
    return result;
}
