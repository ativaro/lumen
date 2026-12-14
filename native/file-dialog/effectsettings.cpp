// Use the installed effects catalogue for translations, capabilities and per-plugin dialogs.
#include "configsync.h"
#include "effectsettings.h"
#include <KConfig>
#include <KConfigGroup>
#include <KPluginFactory>
#include <KQuickConfigModule>
#include <QAbstractItemModel>
#include <QApplication>
#include <QCryptographicHash>
#include <QEventLoop>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLocale>
#include <QLockFile>
#include <QMessageBox>
#include <QQuickItem>
#include <QStandardPaths>
#include <QTimer>
#include <memory>

namespace {
class Catalogue {
public:
    bool load()
    {
        const auto language = qEnvironmentVariable("LUMEN_LANGUAGE");
        if (language == "en" || language == "de") {
            qputenv("LANGUAGE", language.toLatin1());
            QLocale::setDefault(QLocale(language));
        }
        auto plugin = KPluginFactory::instantiatePlugin<KQuickConfigModule>(
            KPluginMetaData::findPluginById("plasma/kcms/systemsettings", "kcm_kwin_effects"));
        if (!plugin)
            return false;
        module.reset(plugin.plugin);
        model = module->property("effectsModel").value<QAbstractItemModel*>();
        if (!model)
            return false;
        const auto names = model->roleNames();
        for (const char* name : { "ServiceNameRole", "NameRole", "DescriptionRole", "CategoryRole",
                 "ExclusiveRole", "SupportedRole", "ConfigurableRole", "EnabledByDefaultRole",
                 "EnabledByDefaultFunctionRole" }) {
            const auto role = names.key(name, -1);
            if (role < 0)
                return false;
            roles.insert(name, role);
        }
        QEventLoop loop;
        QObject::connect(model, &QAbstractItemModel::modelReset, &loop, &QEventLoop::quit);
        QTimer deadline;
        deadline.setSingleShot(true);
        QObject::connect(&deadline, &QTimer::timeout, &loop, &QEventLoop::quit);
        module->load();
        if (!model->rowCount()) {
            deadline.start(2000);
            loop.exec();
        }
        return model->rowCount() > 0;
    }

    QVariant get(int row, const QByteArray& role) const
    {
        return model->index(row, 0).data(roles.value(role));
    }

    std::unique_ptr<KQuickConfigModule> module;
    QAbstractItemModel* model = nullptr;
    QHash<QByteArray, int> roles;
};

QJsonObject collect(const Catalogue& catalogue, KConfig& config)
{
    KConfig local(
        QStandardPaths::writableLocation(QStandardPaths::ConfigLocation) + "/kwinrc", KConfig::SimpleConfig);
    const KConfigGroup own(&local, "Plugins");
    const KConfigGroup plugins(&config, "Plugins");
    QJsonObject effects, scopes;
    for (int i = 0; i < catalogue.model->rowCount(); ++i) {
        const auto id = catalogue.get(i, "ServiceNameRole").toString();
        const auto key = id + "Enabled";
        const auto group = catalogue.get(i, "ExclusiveRole").toString();
        const auto scope = group.isEmpty() ? "id/" + id : "group/" + group;
        const auto choice = own.hasKey(key) ? (own.readEntry(key, false) ? "on" : "off") : "default";
        const bool dynamic = catalogue.get(i, "EnabledByDefaultFunctionRole").toBool();
        int fallback = dynamic ? -1 : int(catalogue.get(i, "EnabledByDefaultRole").toBool());
        config.setReadDefaults(true);
        if (plugins.hasKey(key))
            fallback = int(plugins.readEntry(key, false));
        config.setReadDefaults(false);
        const bool locked = !config.isConfigWritable(false) || plugins.isEntryImmutable(key);
        const bool supported = catalogue.get(i, "SupportedRole").toBool();
        auto revision = scopes[scope].toObject();
        revision[id]
            = QJsonArray { choice, fallback, locked, supported, plugins.readEntry(key, fallback == 1) };
        scopes[scope] = revision;
        effects[id] = QJsonObject { { "id", id }, { "name", catalogue.get(i, "NameRole").toString() },
            { "description", catalogue.get(i, "DescriptionRole").toString() },
            { "category", catalogue.get(i, "CategoryRole").toString() }, { "group", group },
            { "supported", supported }, { "configurable", catalogue.get(i, "ConfigurableRole").toBool() },
            { "choice", choice }, { "default", fallback }, { "locked", locked }, { "scope", scope },
            { "enabled", plugins.hasKey(key) ? int(plugins.readEntry(key, false)) : fallback } };
    }
    for (auto it = effects.begin(); it != effects.end(); ++it) {
        auto effect = it.value().toObject();
        const auto scope = effect.take("scope").toString();
        const auto bytes = QJsonDocument(scopes[scope].toObject()).toJson(QJsonDocument::Compact);
        effect["stamp"]
            = QString::fromLatin1(QCryptographicHash::hash(bytes, QCryptographicHash::Sha256).toHex());
        it.value() = effect;
    }
    return effects;
}
}

QJsonObject effectSettings(const QJsonObject& request)
{
    const bool apply = request["op"] == "effect-apply";
    QLockFile lock(QStandardPaths::writableLocation(QStandardPaths::RuntimeLocation) + "/lumen-effects.lock");
    if (apply && !lock.tryLock(300))
        return { { "error", "busy" } };
    Catalogue catalogue;
    if (!catalogue.load())
        return { { "error", "unavailable" } };
    KConfig config("kwinrc", KConfig::NoGlobals);
    const auto before = collect(catalogue, config);
    if (!apply)
        return { { "effects", before } };
    const auto id = request["id"].toString();
    const auto selected = before[id].toObject();
    if (selected.isEmpty())
        return { { "error", "missing" } };
    if (request["stamp"] != selected["stamp"])
        return { { "error", "changed" } };
    const auto choice = request["choice"].toString();
    if (choice != "on" && choice != "off" && choice != "default")
        return { { "error", "invalid" } };
    const bool enable = choice == "on" || (choice == "default" && selected["default"].toInt() == 1);
    if (choice == "on" && !selected["supported"].toBool())
        return { { "error", "unsupported" } };
    QJsonObject edits { { id, choice } };
    if (enable && !selected["group"].toString().isEmpty()) {
        for (auto it = before.begin(); it != before.end(); ++it) {
            const auto peer = it.value().toObject();
            if (it.key() != id && peer["group"] == selected["group"] && peer["enabled"].toInt() != 0)
                edits[it.key()] = "off";
        }
    }
    KConfigGroup plugins(&config, "Plugins");
    for (auto it = edits.begin(); it != edits.end(); ++it)
        if (before[it.key()].toObject()["locked"].toBool())
            return { { "error", "locked" } };
    for (auto it = edits.begin(); it != edits.end(); ++it) {
        const auto key = it.key() + "Enabled";
        if (it.value() == "default")
            plugins.revertToDefault(key, KConfig::Notify);
        else
            plugins.writeEntry(key, it.value() == "on", KConfig::Notify);
    }
    if (!syncConfigNow(plugins))
        return { { "error", "write" } };
    config.reparseConfiguration();
    const auto after = collect(catalogue, config);
    for (auto it = edits.begin(); it != edits.end(); ++it)
        if (after[it.key()].toObject()["choice"] != it.value())
            return { { "error", "write" } };
    return { { "effects", after }, { "edits", edits } };
}

int configureEffect(const QString& id)
{
    Catalogue catalogue;
    if (catalogue.load()) {
        for (int i = 0; i < catalogue.model->rowCount(); ++i) {
            if (catalogue.get(i, "ServiceNameRole").toString() != id
                || !catalogue.get(i, "ConfigurableRole").toBool())
                continue;
            if (!QMetaObject::invokeMethod(catalogue.module.get(), "configure", Qt::DirectConnection,
                    Q_ARG(QString, id), Q_ARG(QQuickItem*, nullptr)))
                break;
            for (auto* window : QApplication::topLevelWidgets()) {
                if (!window->isVisible() || !window->inherits("KCMultiDialog"))
                    continue;
                window->setWindowTitle(catalogue.get(i, "NameRole").toString() + QStringLiteral(" · Lumen"));
                return QApplication::exec();
            }
            break;
        }
    }
    const bool en = qEnvironmentVariable("LUMEN_LANGUAGE").startsWith("en");
    QMessageBox::warning(nullptr, QStringLiteral("Lumen"),
        en ? QStringLiteral("Effect settings could not be opened.")
           : QStringLiteral("Die Effekteinstellungen konnten nicht geöffnet werden."));
    return 1;
}
