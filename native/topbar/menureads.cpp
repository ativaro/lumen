// SPDX-License-Identifier: MIT
#include "menureads.h"
#include <QJsonDocument>
#include <QJsonObject>
#include <utility>

MenuReads::MenuReads() {
    m_timeout.setInterval(15000);
    m_timeout.setSingleShot(true);
    connect(&m_timeout, &QTimer::timeout, this, &MenuReads::stop);
    connect(&m_process, &QProcess::readyReadStandardOutput, this, &MenuReads::receive);
    connect(&m_process, &QProcess::readyReadStandardError, this,
            [this] { m_process.readAllStandardError(); });
    connect(&m_process, &QProcess::errorOccurred, this, [this](QProcess::ProcessError e) {
        if (e == QProcess::FailedToStart) {
            m_timeout.stop();
            m_ready = false;
        }
    });
    connect(&m_process, &QProcess::finished, this, [this] {
        m_timeout.stop();
        m_ready = false;
        const auto missed = std::exchange(m_pending, {});
        for (const auto &topic : missed)
            emit retry(topic);
    });
}
MenuReads::~MenuReads() {
    m_process.disconnect(this);
    if (m_process.state() != QProcess::NotRunning) {
        m_process.kill();
        m_process.waitForFinished(1000);
    }
}
void MenuReads::start(const QString &program, const QString &language) {
    if (program.isEmpty())
        return;
    if (m_process.state() != QProcess::NotRunning) {
        if (m_ready && !language.isEmpty() && m_language != language)
            stop();
        return;
    }
    m_ready = false;
    m_stopping = false;
    auto env = QProcessEnvironment::systemEnvironment();
    if (!language.isEmpty())
        env.insert("LUMEN_LANGUAGE", language);
    m_process.setProcessEnvironment(env);
    m_process.start(program, {"--menu-reads"});
    m_timeout.start();
}
void MenuReads::stop() {
    m_ready = false;
    m_stopping = true;
    m_timeout.stop();
    m_process.kill();
}
QSet<QString> MenuReads::invalidate() {
    // Replies from before a mutation must never replace the new state.
    if (!m_pending.isEmpty())
        stop();
    return std::exchange(m_pending, {});
}
bool MenuReads::request(const QString &topic, const QString &language) {
    if (!m_ready || (!language.isEmpty() && language != m_language) ||
        (topic != "activity" && topic != "recent"))
        return false;
    if (m_pending.contains(topic))
        return true;
    if (m_process.write(topic.toLatin1() + '\n') < 0) {
        stop();
        return false;
    }
    if (m_pending.isEmpty())
        m_timeout.start();
    m_pending.insert(topic);
    return true;
}
void MenuReads::receive() {
    constexpr int limit = 1024 * 1024;
    while (!m_stopping && m_process.canReadLine()) {
        auto line = m_process.readLine(limit + 1);
        if (line.size() > limit || !line.endsWith('\n')) {
            stop();
            return;
        }
        const auto reply = QJsonDocument::fromJson(line).object();
        if (!m_ready) {
            const auto lang = reply.value("language").toString();
            if (reply.value("ready").toInt() != 1 || (lang != "en" && lang != "de")) {
                stop();
                return;
            }
            m_language = lang;
            m_ready = true;
            m_timeout.stop();
            continue;
        }
        const auto topic = reply.value("topic").toString();
        if (!m_pending.contains(topic) || !reply.value("error").isString()) {
            stop();
            return;
        }
        m_pending.remove(topic);
        if (m_pending.isEmpty())
            m_timeout.stop();
        if (reply.value("error").toString().isEmpty() && reply.value("details").isObject())
            emit detailsReady(topic, reply.value("details").toObject().toVariantMap());
        else
            emit retry(topic);
    }
    if (!m_stopping && m_process.bytesAvailable() > limit)
        stop();
}
