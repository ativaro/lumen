#pragma once
#include <QStringList>
#include <QUrl>

bool isDeviceLocation(const QUrl &url);
int browseDevices(const QString &action, const QList<QUrl> &urls);
