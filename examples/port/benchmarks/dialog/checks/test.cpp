#include "editdialog.h"
#include <QApplication>
#include <QLabel>
#include <QLineEdit>
#include <QPushButton>
#include <QSignalSpy>
#include <QTest>
#include <cstdio>

bool scenario(int i) {
    Backend backend{"Before"};
    EditDialog dialog(backend);
    QSignalSpy accepted(&dialog, &QDialog::accepted);
    QSignalSpy rejected(&dialog, &QDialog::rejected);
    dialog.show();
    dialog.activateWindow();
    QCoreApplication::processEvents();
    auto field = dialog.findChild<QLineEdit *>("nameEdit");
    auto error = dialog.findChild<QLabel *>("errorLabel");
    auto ok = dialog.findChild<QPushButton *>("okButton");
    auto cancel = dialog.findChild<QPushButton *>("cancelButton");
    if (!field || !error || !ok || !cancel) return false;
    if (i == 0)
        return dialog.windowTitle() == "Edit name" && backend.calls == 0
            && field->text() == "Before" && field->hasFocus()
            && field->selectedText() == "Before" && error->text().isEmpty();
    if (i >= 5) {
        field->setText(i == 5 ? "" : " \t ");
        QTest::mouseClick(ok, Qt::LeftButton);
        QCoreApplication::processEvents();
        if (!dialog.isVisible() || !field->hasFocus() || backend.calls
                || backend.name != "Before" || !accepted.empty() || !rejected.empty()
                || !error->isVisible() || error->text() != "Name required") return false;
    }
    field->setText("\t New  name  ");
    switch (i) {
        case 1: case 5: QTest::mouseClick(ok, Qt::LeftButton); break;
        case 2: case 6: QTest::keyClick(field, Qt::Key_Return); break;
        case 3: QTest::mouseClick(cancel, Qt::LeftButton); break;
        default: QTest::keyClick(field, Qt::Key_Escape);
    }
    // Button shortcuts can schedule an animated click. Let it complete
    // and count any duplicate callbacks before checking the result.
    QTest::qWait(250);
    if (dialog.isVisible()) return false;
    if (i == 3 || i == 4 || i == 7)
        return backend.calls == 0 && backend.name == "Before"
            && rejected.size() == 1 && accepted.empty();
    return backend.calls == 1 && backend.name == "New  name"
        && accepted.size() == 1 && rejected.empty();
}

int main(int argc, char **argv) {
    QApplication app(argc, argv);
    const char *names[] = {"initial", "OK", "Return", "Cancel", "Escape",
                           "empty then OK", "spaces then Return", "spaces then Escape"};
    int failures = 0;
    for (int i = 0; i < 8; ++i) {
        bool passed = scenario(i);
        std::printf("%s %s\n", passed ? "PASS" : "FAIL", names[i]);
        if (!passed) ++failures;
    }
    return failures;
}
