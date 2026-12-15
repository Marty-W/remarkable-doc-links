import QtQuick 2.0

MenuRoot {
    id: root
    Component {
        id: settingsComponent
        ColumnLayout {
            id: content
            RM.SettingsRow {
                id: stockSettingsRow
            }
        }
    }
}
