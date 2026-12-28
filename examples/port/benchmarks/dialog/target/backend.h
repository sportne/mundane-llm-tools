#pragma once
#include <QString>

struct Backend {
    QString name = "Initial";
    int calls = 0;
    void save(const QString &value) {
        name = value;
        ++calls;
    }
};
