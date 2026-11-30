// SPDX-License-Identifier: MIT
#pragma once
#include <QDBusMessage>
#include <QDBusServiceWatcher>
#include <QMap>
#include <QTimer>
#include <QVariantList>

class DesktopProgress : public QObject {
    Q_OBJECT
    Q_PROPERTY(QVariantList entries READ entries NOTIFY changed)
public:
    explicit DesktopProgress(QObject *parent=nullptr);
    QVariantList entries() const;
signals:
    void changed();
private slots:
    void update(const QString &uri,const QVariantMap &properties,const QDBusMessage &message);
private:
    struct Entry { QString app; int percent=-1; bool fromJobs=false; };
    QMap<QString,QMap<QString,Entry>> m_senders;
    QDBusServiceWatcher m_owners;
    QTimer m_notify;
};
