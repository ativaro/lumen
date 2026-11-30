#pragma once
#include <KIO/UDSEntry>
#include <QCryptographicHash>
#include <QPromise>
#include <QStringList>
#include <vector>

struct DeviceHashFormat {
    const char *name;
    QCryptographicHash::Algorithm algorithm;
};
inline constexpr DeviceHashFormat deviceHashFormats[]{
    {"SHA-256", QCryptographicHash::Sha256}, {"SHA-512", QCryptographicHash::Sha512},
    {"SHA-1", QCryptographicHash::Sha1}, {"MD5", QCryptographicHash::Md5}
};

struct DeviceDigest {
    QStringList values;
    QString error;
};

// Share the same block stream across methods: selecting a different checksum never rereads the device.
class DeviceHashes {
public:
    DeviceHashes();
    void addData(QByteArrayView block);
    DeviceDigest result() const;
private:
    std::vector<QCryptographicHash> hashes;
};

QString deviceFileChanged();
void hashMountedDeviceFile(QPromise<DeviceDigest> &promise, QString root, QString path, KIO::UDSEntry entry);
