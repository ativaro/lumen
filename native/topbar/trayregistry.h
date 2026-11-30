// SPDX-License-Identifier: MIT
#pragma once
#include <QDBusContext>
#include <QDBusServiceWatcher>
#include <QSet>
#include <QStringList>

// Publishes the standard registration endpoint while Lumen is the session's tray host.
class TrayRegistry final : public QObject, protected QDBusContext {
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface", "org.kde.StatusNotifierWatcher")
    Q_PROPERTY(QStringList RegisteredStatusNotifierItems READ items)
    Q_PROPERTY(bool IsStatusNotifierHostRegistered READ hosted)
    Q_PROPERTY(int ProtocolVersion READ version)
public:
    explicit TrayRegistry(QObject *parent = nullptr);
    void offer();
    QStringList items() const { return m_items; }
    bool hosted() const { return true; }
    int version() const { return 0; }

public slots:
    void RegisterStatusNotifierItem(const QString &nameOrPath);
    void RegisterStatusNotifierHost(const QString &name);

signals:
    void StatusNotifierItemRegistered(const QString &identity);
    void StatusNotifierItemUnregistered(const QString &identity);
    void StatusNotifierHostRegistered();
    void StatusNotifierHostUnregistered();

private:
    bool owns(const QString &name) const;
    QDBusServiceWatcher m_clients;
    QStringList m_items;
    QSet<QString> m_hosts;
    bool m_exported = false;
};
