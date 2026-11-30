// SPDX-License-Identifier: MIT
#pragma once
#include <QProcess>
#include <QSet>
#include <QTimer>
#include <QVariantMap>

class MenuReads : public QObject {
    Q_OBJECT
  public:
    MenuReads();
    ~MenuReads() override;
    void start(const QString &program, const QString &language = {});
    bool request(const QString &topic, const QString &language);
    QSet<QString> invalidate();
  signals:
    void detailsReady(const QString &topic, const QVariantMap &details);
    void retry(const QString &topic);

  private:
    void receive();
    void stop();
    QProcess m_process;
    QTimer m_timeout;
    QString m_language;
    bool m_ready = false, m_stopping = false;
    QSet<QString> m_pending;
};
