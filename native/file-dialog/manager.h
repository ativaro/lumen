#pragma once
#include <QDBusContext>
#include <QObject>
class FileManager : public QObject, protected QDBusContext {
    Q_OBJECT
    Q_CLASSINFO("D-Bus Interface", "org.freedesktop.FileManager1")
  public slots:
    void ShowItems(const QStringList &uris, const QString &startup);
    void ShowFolders(const QStringList &uris, const QString &startup);
    void ShowItemProperties(const QStringList &uris, const QString &startup);

  private:
    void launch(const QStringList &uris, const QString &action, const QString &startup);
};
