#pragma once
#include "devicebrowser.h"
#include <KDirOperator>
#include <QLocale>
#include <QMap>
#include <functional>

inline QString deviceLabel(const char *de, const char *en) {
    return QLocale().language() == QLocale::German ? QString::fromUtf8(de) : QString::fromUtf8(en);
}

QUrl deviceParent(QUrl url);

class DeviceOperator final : public KDirOperator {
public:
    using KDirOperator::KDirOperator;
    QUrl physical(const QUrl &logical) const;
    QUrl logical(const QUrl &actual) const;
    const QString &mountRoot() const { return mountedPath; }
    bool allows(const QUrl &url) const;
    void cdUp() override;
    void setUrl(const QUrl &url, bool clearForward) override;
    std::function<void(const QString &)> onError;
private:
    QMap<QString, QUrl> knownStorage;
    QUrl storage;
    QString mountedPath;
    unsigned request = 0;
};
