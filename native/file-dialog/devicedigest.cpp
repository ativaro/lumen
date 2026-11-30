#include "devicedigest.h"
#include "deviceoperator.h"
#include <QDir>
#include <QFile>
#include <cerrno>
#include <fcntl.h>
#include <linux/openat2.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

DeviceHashes::DeviceHashes() {
    for (const auto &format : deviceHashFormats) hashes.emplace_back(format.algorithm);
}

void DeviceHashes::addData(QByteArrayView block) {
    for (auto &hash : hashes) hash.addData(block);
}

DeviceDigest DeviceHashes::result() const {
    DeviceDigest result;
    for (const auto &hash : hashes) result.values.append(QString::fromLatin1(hash.result().toHex()));
    return result;
}

QString deviceFileChanged() {
    return deviceLabel("Die Datei hat sich geändert. Öffne ihre Eigenschaften erneut.",
                       "The file has changed. Open its properties again.");
}

namespace {
struct Fd {
    const int value;
    explicit Fd(int fd) : value(fd) {}
    ~Fd() { if (value >= 0) ::close(value); }
    Fd(const Fd &) = delete;
    Fd &operator=(const Fd &) = delete;
};

bool sameFile(const struct stat &a, const struct stat &b) {
    return a.st_dev == b.st_dev && a.st_ino == b.st_ino && a.st_size == b.st_size &&
           a.st_ctim.tv_sec == b.st_ctim.tv_sec && a.st_ctim.tv_nsec == b.st_ctim.tv_nsec &&
           a.st_mtim.tv_sec == b.st_mtim.tv_sec && a.st_mtim.tv_nsec == b.st_mtim.tv_nsec;
}

}

// A KDE Connect mount can change while the dialog is open. Read through a single
// descriptor confined to the selected share, and recheck its name before publishing.
void hashMountedDeviceFile(QPromise<DeviceDigest> &promise, QString root, QString path, KIO::UDSEntry entry) {
    if (promise.isCanceled()) return;
    const Fd directory(::open(QFile::encodeName(root).constData(), O_PATH | O_DIRECTORY | O_CLOEXEC));
    const auto relative = QFile::encodeName(QDir(root).relativeFilePath(path));
    auto openItem = [&](quint64 flags) {
        const open_how how{flags | O_NOFOLLOW | O_CLOEXEC, 0, RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS};
        return static_cast<int>(::syscall(SYS_openat2, directory.value, relative.constData(), &how, sizeof(how)));
    };
    const Fd fd(openItem(O_RDONLY | O_NONBLOCK));
    struct stat before{}, after{};
    if (directory.value < 0 || fd.value < 0 || ::fstat(fd.value, &before) != 0 || !S_ISREG(before.st_mode)) {
        promise.addResult(DeviceDigest{{}, deviceLabel("Die Gerätedatei ist nicht lesbar.", "The device file cannot be read.")});
        return;
    }
    auto matches = [&](uint key, qint64 value) { return !entry.contains(key) || entry.numberValue(key) == value; };
    if (!matches(KIO::UDSEntry::UDS_INODE, before.st_ino) || !matches(KIO::UDSEntry::UDS_DEVICE_ID, before.st_dev) ||
        !matches(KIO::UDSEntry::UDS_SIZE, before.st_size) ||
        !matches(KIO::UDSEntry::UDS_MODIFICATION_TIME, before.st_mtim.tv_sec)) {
        promise.addResult(DeviceDigest{{}, deviceFileChanged()});
        return;
    }
    DeviceHashes hashes;
    QByteArray buffer(256 * 1024, Qt::Uninitialized);
    qint64 total = 0;
    promise.setProgressRange(0, 100);
    while (!promise.isCanceled()) {
        const auto count = ::read(fd.value, buffer.data(), buffer.size());
        if (count < 0 && errno == EINTR) continue;
        if (count < 0) {
            promise.addResult(DeviceDigest{{}, deviceLabel("Lesen vom Gerät fehlgeschlagen.", "Could not read from the device.")});
            return;
        }
        if (!count) break;
        hashes.addData(QByteArrayView(buffer.constData(), count));
        total += count;
        if (total > before.st_size) {
            promise.addResult(DeviceDigest{{}, deviceFileChanged()});
            return;
        }
        if (before.st_size > 0) promise.setProgressValue(qMin(99, int(100.0 * total / before.st_size)));
    }
    if (promise.isCanceled()) return;
    const Fd finalFile(openItem(O_PATH));
    if (total != before.st_size || finalFile.value < 0 || ::fstat(finalFile.value, &after) != 0 || !sameFile(before, after)) {
        promise.addResult(DeviceDigest{{}, deviceFileChanged()});
        return;
    }
    promise.addResult(hashes.result());
}
