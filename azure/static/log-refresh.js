function refreshVisibleLogs() {
    if (document.hidden || document.querySelector(".modal.show,dialog[open]")) {
        window.setTimeout(refreshVisibleLogs, 5000);
        return;
    }
    window.location.reload();
}
window.setTimeout(refreshVisibleLogs, 5000);
