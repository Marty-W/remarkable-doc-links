import QtQuick 2.0

FocusScope {
    id: root

    function _open_helper(entry, page) {
        Settings.lastOpen = document.id;
    }

    Item {
        id: tocContainer
        TocState {
            id: tocState
        }
    }

    onDocumentChanged: {
        if (!!document) {
            documentView.loadToc();
        }
    }

    Connections {
        target: document
        function onTocReceived(results) {
            documentView._nativeTocModel = results || [];
        }
        function onPageCountChanged() {
            documentView.updatePageCount();
        }
    }

    onCloseClicked: {
        h7404132745648359986.h3336948594954475301 = false;
    }
}
