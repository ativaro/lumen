#pragma once
#include <QObject>
#include <memory>

class QQmlEngine;
class QQuickWindow;
class OutputOrderWatcher;

class AudioIndicator final : public QObject {
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface", "org.lumen.AudioIndicator")
public:
    explicit AudioIndicator(QQmlEngine &engine);
    ~AudioIndicator() override;
public Q_SLOTS:
    Q_SCRIPTABLE bool ShowLevel(bool microphone, int level, int maximum, bool muted);
private:
    QQmlEngine &engine;
    OutputOrderWatcher *order;
    std::unique_ptr<QQuickWindow> window;
};
