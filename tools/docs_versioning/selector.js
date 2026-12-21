/* Developed by: WaLSA Team - Shahin Jafarzadeh et al.
 * Part of WaLSAtools: https://github.com/WaLSAteam/WaLSAtools
 * Licence: Apache License, Version 2.0.
 */
if (window.walsaDocsVersionSelector || !document.currentScript) {
    return;
}
const siteRoot = new URL("../", document.currentScript.src);

function currentEntry(path) {
    const entries = walsaDocsVersions.entries;
    return entries.find(item => item.path && path.startsWith(item.path + "/")) || entries[0];
}

function currentPage() {
    const path = decodeURIComponent(window.location.pathname.slice(siteRoot.pathname.length));
    const entry = currentEntry(path);
    let route = entry.path ? path.slice(entry.path.length + 1) : path;
    if (route.endsWith("index.html")) {
        route = route.slice(0, -"index.html".length);
    }
    if (!entry.pages.includes(route) && entry.pages.includes(route + "/")) {
        route += "/";
    }
    return route;
}

function destination(versionPath) {
    const entry = walsaDocsVersions.entries.find(item => item.path === versionPath);
    if (!entry) {
        return siteRoot;
    }
    const route = currentPage();
    const available = entry.pages.includes(route);
    const relative = (entry.path ? entry.path + "/" : "") + (available ? route : "");
    const target = new URL(relative.split("/").map(encodeURIComponent).join("/"), siteRoot);
    if (available) {
        target.search = window.location.search;
        target.hash = window.location.hash;
    }
    return target;
}

// Capture the current page at selection time, including on sites using
// in-page navigation between articles.
if (!window.walsaDocsVersionSelector) {
    window.walsaDocsVersionSelector = true;
    const syncSelection = () => {
        const select = document.getElementById("walsa-docs-version");
        if (select) {
            select.value = currentEntry(decodeURIComponent(
                window.location.pathname.slice(siteRoot.pathname.length))).path;
        }
    };
    syncSelection();
    window.addEventListener("pageshow", syncSelection);
    document.addEventListener("change", event => {
        if (event.target.id === "walsa-docs-version") {
            window.location.assign(destination(event.target.value).href);
        }
    });
    document.addEventListener("click", event => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
            return;
        }
        const home = event.target.closest("[data-walsa-home]");
        const current = event.target.closest("[data-walsa-latest]");
        if (home || current) {
            event.preventDefault();
            event.stopImmediatePropagation();
            window.location.assign(home ? siteRoot.href : destination("").href);
        }
    }, true);
}
