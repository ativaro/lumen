#include "volumekeys.h"
#include <KGlobalAccel>
#include <QAction>
#include <QCoreApplication>
#include <QFile>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLocale>
#include <QSettings>
#include <QStandardPaths>

VolumeKeys::VolumeKeys()
{
    registerKeys(true);
    const auto bin = qEnvironmentVariable("LUMEN_BIN_DIR", QCoreApplication::applicationDirPath());
    process.setProgram(bin + "/lumen-audio-devices");
    if (!QFileInfo(process.program()).isExecutable() || !QFileInfo(bin + "/lumen-notice-settings").isExecutable())
        return;
    runtime = QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation);
    subscriber.setProgram(QStringLiteral("/usr/bin/pactl"));
    subscriber.setArguments({"subscribe"});
    auto environment = QProcessEnvironment::systemEnvironment();
    environment.insert("LC_ALL", "C");
    subscriber.setProcessEnvironment(environment);
    syncTimer.setSingleShot(true);
    connect(&syncTimer, &QTimer::timeout, this, [this] { syncPending = true; next(); });
    connect(&subscriber, &QProcess::started, this, [this] { syncTimer.start(35); });
    connect(&subscriber, &QProcess::readyReadStandardOutput, this, [this] {
        while (subscriber.canReadLine()) {
            const auto event = subscriber.readLine();
            if ((event.contains(" on sink #") || event.contains(" on source #") || event.contains(" on card #"))
                && !syncTimer.isActive()) syncTimer.start(10);
        }
    });
    connect(&subscriber, &QProcess::finished, this, [this] {
        QTimer::singleShot(1000, this, &VolumeKeys::refreshMuteWatch);
    });
    connect(&subscriber, &QProcess::errorOccurred, this, [this](QProcess::ProcessError error) {
        if (error == QProcess::FailedToStart) QTimer::singleShot(1000, this, &VolumeKeys::refreshMuteWatch);
    });
    connect(&process, &QProcess::finished, this, [this] {
        const auto error = QJsonDocument::fromJson(process.readAllStandardOutput()).object().value("error").toString();
        if (!error.isEmpty()) {
            qWarning() << "Lumen Sound:" << error;
            if (process.arguments().contains("--sync-global-mute")) syncTimer.start(1000);
        }
        refreshMuteWatch();
        next();
    });
    connect(&process, &QProcess::errorOccurred, this, [this](QProcess::ProcessError error) {
        if (error == QProcess::FailedToStart) pending.clear();
    });
    ready = registerKeys(false);
    refreshMuteWatch();
}

bool VolumeKeys::registerKeys(bool media)
{
    QFile catalog(media ? ":/lumen/mediakeys.json" : ":/lumen/soundkeys.json");
    if (!catalog.open(QIODevice::ReadOnly)) return false;
    const auto keys = QJsonDocument::fromJson(catalog.readAll()).array();
    bool complete = !keys.isEmpty();
    auto language = qEnvironmentVariable("LUMEN_LANGUAGE");
    if (language != "de" && language != "en")
        language = QSettings("Lumen", "Assistant").value("uiLanguage").toString();
    if (language != "de" && language != "en")
        language = QLocale::system().language() == QLocale::German ? "de" : "en";
    for (const auto &entry : keys) {
        const auto key = entry.toObject();
        const auto id = key.value("id").toString();
        auto *action = new QAction(key.value(language).toString(), this);
        action->setObjectName(id);
        action->setProperty("componentName", media ? "lumen-media" : "lumen-sound");
        action->setProperty("componentDisplayName", media ? "Lumen Media" : "Lumen Sound");
        if (media) {
            const auto method = key.value("method").toString();
            action->setAutoRepeat(method.startsWith("Seek"));
            connect(action, &QAction::triggered, this, [this, method] { Q_EMIT mediaPressed(method); });
        } else {
            const auto direction = id.sliced(QStringLiteral("volume-").size());
            const bool toggle = direction == "mute" || direction == "mic-mute";
            action->setAutoRepeat(!toggle);
            connect(action, &QAction::triggered, this, [this, direction, toggle] {
                if (toggle || pending.size() < 8)
                    pending.enqueue({direction, toggle ? QDeadlineTimer(QDeadlineTimer::Forever) : QDeadlineTimer(250)});
                next();
            });
        }
        // Load saved mappings; a fresh registration must never grab a personal key.
        if (KGlobalAccel::self()->setShortcut(action, {})) registered.insert(id);
        else complete = false;
    }
    return complete;
}

void VolumeKeys::refreshMuteWatch()
{
    const bool active = !runtime.isEmpty() && (QFileInfo::exists(runtime + "/lumen-global-mute-outputs.json")
        || QFileInfo::exists(runtime + "/lumen-global-mute-inputs.json"));
    if (active && subscriber.state() == QProcess::NotRunning) subscriber.start();
    if (!active) {
        syncPending = false;
        syncTimer.stop();
        if (subscriber.state() != QProcess::NotRunning) subscriber.terminate();
    }
}

void VolumeKeys::next()
{
    if (process.state() != QProcess::NotRunning) return;
    while (!pending.isEmpty() && pending.head().expires.hasExpired()) pending.dequeue();
    if (!pending.isEmpty()) process.setArguments({"--volume-key", pending.dequeue().direction});
    else if (syncPending) {
        syncPending = false;
        process.setArguments({"--sync-global-mute"});
    } else return;
    process.start();
}
