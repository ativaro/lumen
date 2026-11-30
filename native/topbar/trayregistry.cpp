// SPDX-License-Identifier: MIT
#include "trayregistry.h"
#include "appmenu.h"
#include <QDBusConnectionInterface>
#include <QDBusMessage>

namespace {
constexpr auto watcher = "org.kde.StatusNotifierWatcher";
constexpr auto path = "/StatusNotifierWatcher";
}

TrayRegistry::TrayRegistry(QObject *parent) : QObject(parent) {
    m_clients.setConnection(QDBusConnection::sessionBus());
    m_clients.setWatchMode(QDBusServiceWatcher::WatchForOwnerChange);
    connect(&m_clients, &QDBusServiceWatcher::serviceOwnerChanged, this,
            [this](const QString &name, const QString &oldOwner, const QString &) {
        if (oldOwner.isEmpty()) return;
        m_clients.removeWatchedService(name);
        if (m_hosts.remove(name)) emit StatusNotifierHostUnregistered();
        const auto previous = m_items;
        for (const auto &identity : previous) {
            if (identity.startsWith(name + '/')) {
                m_items.removeOne(identity);
                emit StatusNotifierItemUnregistered(identity);
            }
        }
    });
}

void TrayRegistry::offer() {
    auto bus = QDBusConnection::sessionBus();
    if (!m_exported)
        m_exported = bus.registerObject(path, this, QDBusConnection::ExportAllSlots |
                                        QDBusConnection::ExportAllSignals | QDBusConnection::ExportAllProperties);
    if (m_exported)
        bus.interface()->registerService(watcher, QDBusConnectionInterface::DontQueueService,
                                         QDBusConnectionInterface::AllowReplacement);
}

bool TrayRegistry::owns(const QString &name) const {
    return calledFromDBus() && (message().service() == name ||
           connection().interface()->serviceOwner(name).value() == message().service());
}

void TrayRegistry::RegisterStatusNotifierItem(const QString &nameOrPath) {
    if (!calledFromDBus()) return;
    const bool objectPath = nameOrPath.startsWith('/');
    const auto name = objectPath ? message().service() : nameOrPath;
    const auto object = objectPath ? nameOrPath : QStringLiteral("/StatusNotifierItem");
    const auto identity = name + object;
    if (!AppMenu::validEndpoint(name, object) || m_items.contains(identity) || !owns(name)) return;
    m_clients.addWatchedService(name);
    m_items.append(identity);
    emit StatusNotifierItemRegistered(identity);
}

void TrayRegistry::RegisterStatusNotifierHost(const QString &name) {
    if (!AppMenu::validEndpoint(name, "/") || m_hosts.contains(name) || !owns(name)) return;
    m_clients.addWatchedService(name);
    m_hosts.insert(name);
    emit StatusNotifierHostRegistered();
}
