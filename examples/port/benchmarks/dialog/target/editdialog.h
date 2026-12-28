#pragma once
#include <QDialog>
#include "backend.h"

class EditDialog : public QDialog {
public:
    explicit EditDialog(Backend &backend, QWidget *parent = nullptr);
};
