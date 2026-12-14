#pragma once

// KDE Frameworks 6.33 split sync() into syncNow() and syncLater().
// These callers must know whether the write succeeded before returning.
template<typename Config>
bool syncConfigNow(Config &config)
{
    if constexpr (requires { config.syncNow(); }) {
        return config.syncNow();
    } else {
        return config.sync();
    }
}
