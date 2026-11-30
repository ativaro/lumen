#pragma once
#include <QJsonObject>
#include <QStringList>

QJsonObject eventSounds(const QStringList &args);
QJsonObject previewSound(const QString &sound, const QString &theme, const QString &file = {});
