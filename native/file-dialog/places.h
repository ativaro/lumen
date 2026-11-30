#pragma once
#include <QUrl>

bool isDesktopPlace(const QUrl &url);
int listDesktopPlace(const QUrl &url, const QString &filter, const QStringList &members, bool onlyMembers);
int listNetworkPlaces(const QString &root);
