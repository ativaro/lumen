#pragma once
#include <KIO/UDSEntry>
#include <QJsonObject>
#include <QStringList>

QJsonObject trashRow(const KIO::UDSEntry &entry);
int browseTrash(const QStringList &args);
