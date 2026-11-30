#pragma once
#include <QDeadlineTimer>
#include <QObject>
#include <QProcess>
#include <QQueue>
#include <QSet>
#include <QTimer>

class VolumeKeys final : public QObject {
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface", "org.lumen.SoundKeys")
public:
    VolumeKeys();
public Q_SLOTS:
    Q_SCRIPTABLE bool Ready() const { return ready; }
    Q_SCRIPTABLE bool Supports(const QString &action) const { return registered.contains(action); }
Q_SIGNALS:
    void mediaPressed(const QString &method);
private:
    bool registerKeys(bool media);
    QSet<QString> registered;
    void next();
    void refreshMuteWatch();
    QProcess subscriber;
    QTimer syncTimer;
    QString runtime;
    bool syncPending = false;
    QProcess process;
    struct Press { QString direction; QDeadlineTimer expires; };
    QQueue<Press> pending;
    bool ready = false;
};
