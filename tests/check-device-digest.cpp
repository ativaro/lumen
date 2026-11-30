#include "devicedigest.h"
#include <QCoreApplication>
#include <QFile>
#include <QFuture>
#include <QTemporaryDir>
#include <cstdio>
#include <stdexcept>

namespace {
void require(bool condition, const char *explanation) {
    if (!condition) throw std::runtime_error(explanation);
}
void writeFile(const QString &path, const QByteArray &bytes) {
    QFile out(path);
    require(out.open(QIODevice::WriteOnly) && out.write(bytes) == bytes.size(), "cannot write fixture");
}
DeviceDigest readFile(const QString &root, const QString &path, KIO::UDSEntry entry = {}) {
    QPromise<DeviceDigest> promise;
    auto result = promise.future();
    promise.start();
    hashMountedDeviceFile(promise, root, path, entry);
    promise.finish();
    return result.result();
}
}

int main(int argc, char **argv) {
    QCoreApplication app(argc, argv);
    try {
        QTemporaryDir share, elsewhere;
        require(share.isValid() && elsewhere.isValid(), "temporary directory unavailable");
        const auto file = share.filePath("Device #1%.txt");
        writeFile(file, "abc");
        auto read = readFile(share.path(), file);
        require(read.error.isEmpty() && read.values == QStringList{
                    "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
                    "ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a"
                    "2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f",
                    "a9993e364706816aba3e25717850c26c9cd0d89d", "900150983cd24fb0d6963f7d28e17f72"},
                "incorrect digests for abc");
        KIO::UDSEntry stale;
        stale.fastInsert(KIO::UDSEntry::UDS_SIZE, 4);
        read = readFile(share.path(), file, stale);
        require(read.values.isEmpty() && !read.error.isEmpty(), "changed metadata accepted");
        writeFile(file, {});
        read = readFile(share.path(), file);
        require(read.error.isEmpty() && read.values.value(0) == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
                "incorrect SHA-256 for empty file");
        require(QFile::link(elsewhere.path(), share.filePath("linked")), "cannot set up link");
        writeFile(elsewhere.filePath("outside.txt"), "test");
        read = readFile(share.path(), share.filePath("linked/outside.txt"));
        require(!read.error.isEmpty() && read.values.isEmpty(), "followed an intermediate link outside the share");
        read = readFile(share.path(), share.path());
        require(!read.error.isEmpty() && read.values.isEmpty(), "returned a digest for a directory");
        QPromise<DeviceDigest> promise;
        auto canceled = promise.future();
        promise.start();
        canceled.cancel();
        hashMountedDeviceFile(promise, share.path(), file, {});
        promise.finish();
        require(canceled.resultCount() == 0, "canceled work published a digest");
    } catch (const std::exception &error) {
        std::fprintf(stderr, "%s\n", error.what());
        return 1;
    }
    std::puts("Passed SHA-256 vectors, SHA-512, SHA-1, MD5, stale metadata, device share boundaries, directory and cancellation.");
    return 0;
}
