#include <Xm/TextF.h>
#include <string>

extern Widget editor, nameEdit, errorLabel;
extern std::string current_name();
extern void save_name(const std::string &);

static void set_error(const char *message) {
    XmString text = XmStringCreateLocalized(const_cast<char *>(message));
    XtVaSetValues(errorLabel, XmNlabelString, text, nullptr);
    XmStringFree(text);
}

void on_show(Widget, XtPointer, XtPointer) {
    auto value = current_name();
    XmTextFieldSetString(nameEdit, value.data());
    set_error("");
    XmProcessTraversal(nameEdit, XmTRAVERSE_CURRENT);
    XmTextFieldSetSelection(nameEdit, 0, XmTextFieldGetLastPosition(nameEdit), CurrentTime);
}

void on_ok(Widget, XtPointer, XtPointer) {
    char *raw = XmTextFieldGetString(nameEdit);
    std::string value(raw);
    XtFree(raw);
    const auto first = value.find_first_not_of(" \t");
    if (first == std::string::npos) {
        set_error("Name required");
        XmProcessTraversal(nameEdit, XmTRAVERSE_CURRENT);
        return;
    }
    save_name(value.substr(first, value.find_last_not_of(" \t") - first + 1));
    XtUnmanageChild(editor);
}

void on_cancel(Widget, XtPointer, XtPointer) {
    XtUnmanageChild(editor);
}
