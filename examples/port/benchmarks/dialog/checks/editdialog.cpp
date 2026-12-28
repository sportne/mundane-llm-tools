#include "editdialog.h"
#include <QLabel>
#include <QLineEdit>
#include <QPushButton>
#include <QVBoxLayout>

EditDialog::EditDialog(Backend &backend, QWidget *parent) : QDialog(parent) {
    setWindowTitle("Edit name");
    auto layout = new QVBoxLayout(this);
    auto field = new QLineEdit(backend.name);
    auto error = new QLabel;
    auto ok = new QPushButton("OK");
    auto cancel = new QPushButton("Cancel");
    field->setObjectName("nameEdit");
    error->setObjectName("errorLabel");
    ok->setObjectName("okButton");
    cancel->setObjectName("cancelButton");
    layout->addWidget(field);
    layout->addWidget(error);
    layout->addWidget(ok);
    layout->addWidget(cancel);
    ok->setDefault(true);
    field->setFocus();
    field->selectAll();
    connect(cancel, &QPushButton::clicked, this, &QDialog::reject);
    connect(ok, &QPushButton::clicked, this, [this, field, error, &backend] {
        auto value = field->text().trimmed();
        if (value.isEmpty()) {
            error->setText("Name required");
            field->setFocus();
            return;
        }
        backend.save(value);
        accept();
    });
}
