#!/usr/bin/env python3
"""
M3U Playlist Editor complet (PyQt5)
- Arbre par catégorie (Channels / Movies / Series)
- Supprimer flux ou catégorie entière
- Réorganiser flux/catégories par glisser-déposer
- Recherche positive / négative avec "ou" (!texte ou !texte2)
- Sauvegarde et chargement M3U
- Gestion des flux/catégories supprimés (removed.json)
- Création / édition / application de filtres (filters.json)
- Charger playlist depuis URL (HTTP/HTTPS)
"""

import sys
import re
import json
from pathlib import Path
from urllib.parse import urlparse

import requests
from PyQt5 import QtWidgets, QtCore

EXTINF_RE = re.compile(r"#EXTINF:[^,]*,(.*)")
GROUP_RE = re.compile(r'group-title="([^"]+)"', re.IGNORECASE)

DEFAULT_CATEGORIES = ["Channels", "Movies", "Series"]
REMOVED_FILE = "removed.json"
FILTERS_FILE = "filters.json"


class M3UEntry:
    def __init__(self, name: str, url: str, category: str = "Channels", raw_extinf: str = ""):
        self.name = name
        self.url = url
        self.category = category
        self.raw_extinf = raw_extinf

    def to_extinf(self):
        if self.raw_extinf and ',' in self.raw_extinf:
            prefix = self.raw_extinf.rsplit(',', 1)[0]
            return f"{prefix},{self.name}"
        return f"#EXTINF:-1 group-title=\"{self.category}\",{self.name}"


class TreeItem(QtWidgets.QTreeWidgetItem):
    def __init__(self, *args, entry: M3UEntry = None):
        super().__init__(*args)
        self.entry = entry


class M3UEditor(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("M3U Playlist Editor - Catégories")
        self.resize(1000, 600)

        # Arbre hiérarchique
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(["Name", "URL"])
        self.tree.setColumnWidth(0, 300)
        self.tree.setAlternatingRowColors(True)
        self.tree.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked)
        self.tree.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
        self.tree.viewport().setAcceptDrops(True)
        self.tree.setAcceptDrops(True)
        self.tree.dropEvent = self._drop_event_override(self.tree.dropEvent)
        self.tree.customContextMenuRequested.connect(self.on_context_menu)
        self.tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.tree.itemChanged.connect(self.on_item_changed)

        self.status = self.statusBar()
        self.current_file = None

        # Flux et catégories supprimés
        self.removed = {"categories": [], "urls": []}
        self.load_removed_data()

        # Filtres (remove list & order list)
        self.filters = self.load_filters()

        # Layout
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)

        # Recherche
        self.search_input = QtWidgets.QLineEdit()
        self.search_input.setPlaceholderText("🔍 Rechercher par nom ou URL (ex: !|FR| ou !|EN|)")
        self.search_input.textChanged.connect(self.apply_filter)
        layout.addWidget(self.search_input)
        layout.addWidget(self.tree)

        # Boutons
        buttons = QtWidgets.QHBoxLayout()
        btn_load = QtWidgets.QPushButton("📂 Charger (fichier)")
        btn_load.clicked.connect(self.load_m3u)
        btn_load_url = QtWidgets.QPushButton("🌐 Charger (URL)")
        btn_load_url.clicked.connect(self.load_m3u_from_url)
        btn_save = QtWidgets.QPushButton("💾 Sauvegarder")
        btn_save.clicked.connect(self.save_m3u)
        btn_add = QtWidgets.QPushButton("➕ Ajouter flux")
        btn_add.clicked.connect(self.add_entry)
        btn_remove = QtWidgets.QPushButton("🗑 Supprimer")
        btn_remove.clicked.connect(self.remove_selected)
        buttons.addWidget(btn_load)
        buttons.addWidget(btn_load_url)
        buttons.addWidget(btn_save)
        buttons.addWidget(btn_add)
        buttons.addWidget(btn_remove)
        layout.addLayout(buttons)

        # Filters toolbar
        filter_buttons = QtWidgets.QHBoxLayout()
        btn_create_filter = QtWidgets.QPushButton("✨ Créer filtre")
        btn_create_filter.clicked.connect(self.create_filter_dialog)
        btn_edit_filter = QtWidgets.QPushButton("🧩 Gérer filtres")
        btn_edit_filter.clicked.connect(self.manage_filters_dialog)
        btn_apply_filter = QtWidgets.QPushButton("⚙️ Appliquer filtre (courant)")
        btn_apply_filter.clicked.connect(self.apply_filter_dialog)
        btn_apply_filter_other = QtWidgets.QPushButton("⚙️ Appliquer filtre sur autre fichier")
        btn_apply_filter_other.clicked.connect(self.apply_filter_to_other)
        filter_buttons.addWidget(btn_create_filter)
        filter_buttons.addWidget(btn_edit_filter)
        filter_buttons.addWidget(btn_apply_filter)
        filter_buttons.addWidget(btn_apply_filter_other)
        layout.addLayout(filter_buttons)

        # Menu
        menubar = self.menuBar()
        file_menu = menubar.addMenu("Fichier")
        file_menu.addAction("Charger (fichier)", self.load_m3u)
        file_menu.addAction("Charger (URL)", self.load_m3u_from_url)
        file_menu.addAction("Sauvegarder", self.save_m3u)
        edit_menu = menubar.addMenu("Édition")
        edit_menu.addAction("Ajouter entrée", self.add_entry)
        edit_menu.addAction("Supprimer sélection", self.remove_selected)
        filter_menu = menubar.addMenu("Filtres")
        filter_menu.addAction("Créer filtre", self.create_filter_dialog)
        filter_menu.addAction("Gérer filtres", self.manage_filters_dialog)
        filter_menu.addAction("Appliquer filtre (courant)", self.apply_filter_dialog)

        # Initialiser catégories par défaut
        for cat in DEFAULT_CATEGORIES:
            self._add_category_node(cat)

    # ---------- Drag-drop override ----------
    def _drop_event_override(self, original_drop):
        def wrapper(event):
            original_drop(event)
            # Ensure no entries exist as top-level items (if they do, move them to Channels)
            for i in range(self.tree.topLevelItemCount() - 1, -1, -1):
                top = self.tree.topLevelItem(i)
                # If top has a URL in column 1 and isn't a category with children, treat it as entry: move into Channels
                if top.childCount() == 0 and top.text(1):
                    # move to Channels
                    ch = self._add_category_node("Channels")
                    node = QtWidgets.QTreeWidgetItem([top.text(0), top.text(1)])
                    node.setFlags(node.flags() | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsEditable)
                    ch.addChild(node)
                    self.tree.takeTopLevelItem(i)
        return wrapper

    # ---------- Categories / Tree ----------
    def _add_category_node(self, name):
        for i in range(self.tree.topLevelItemCount()):
            if self.tree.topLevelItem(i).text(0) == name:
                return self.tree.topLevelItem(i)
        node = QtWidgets.QTreeWidgetItem([name])
        node.setFirstColumnSpanned(True)
        node.setFlags(node.flags() | QtCore.Qt.ItemIsDropEnabled | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsEditable)
        self.tree.addTopLevelItem(node)
        return node

    def add_entry(self):
        name, ok1 = QtWidgets.QInputDialog.getText(self, "Nom du flux", "Nom :")
        if not ok1 or not name:
            return
        url, ok2 = QtWidgets.QInputDialog.getText(self, "URL du flux", "URL :")
        if not ok2 or not url:
            return
        cats = [self.tree.topLevelItem(i).text(0) for i in range(self.tree.topLevelItemCount())]
        if not cats:
            cats = DEFAULT_CATEGORIES
        cat, ok3 = QtWidgets.QInputDialog.getItem(self, "Catégorie", "Catégorie :", cats, 0, False)
        if not ok3:
            return
        node = TreeItem([name, url], entry=M3UEntry(name, url, category=cat))
        node.setFlags(node.flags() | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsEditable)
        self._add_category_node(cat).addChild(node)
        self._expand_all_categories()

    def add_row(self, entry: M3UEntry):
        parent = self._add_category_node(entry.category)
        child = TreeItem([entry.name, entry.url], entry=entry)
        child.setFlags(child.flags() | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsEditable)
        parent.addChild(child)

    def on_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        menu = QtWidgets.QMenu()
        if item is None:
            menu.addAction("Ajouter catégorie", lambda: self.add_category_dialog())
            menu.exec_(self.tree.viewport().mapToGlobal(pos))
            return
        if item.parent() is None:
            act_add = menu.addAction("Ajouter flux")
            act_rename = menu.addAction("Renommer catégorie")
            act_delete = menu.addAction("Supprimer catégorie")
            act = menu.exec_(self.tree.viewport().mapToGlobal(pos))
            if act == act_add:
                self.add_entry_to_category(item)
            elif act == act_rename:
                new, ok = QtWidgets.QInputDialog.getText(self, "Renommer catégorie", "Nouveau nom :", text=item.text(0))
                if ok and new:
                    item.setText(0, new)
            elif act == act_delete:
                self.remove_selected()
        else:
            act_edit = menu.addAction("Éditer entrée")
            act_open = menu.addAction("Ouvrir URL dans le navigateur")
            act_move = menu.addAction("Déplacer vers une catégorie...")
            act_delete = menu.addAction("Supprimer entrée")
            act = menu.exec_(self.tree.viewport().mapToGlobal(pos))
            if act == act_edit:
                self.edit_entry(item)
            elif act == act_open:
                import webbrowser
                webbrowser.open(item.text(1))
            elif act == act_move:
                self.move_entry_dialog(item)
            elif act == act_delete:
                self.remove_selected()

    def add_category_dialog(self):
        name, ok = QtWidgets.QInputDialog.getText(self, "Ajouter catégorie", "Nom de la catégorie :")
        if ok and name:
            self._add_category_node(name)

    def add_entry_to_category(self, category_item):
        name, ok1 = QtWidgets.QInputDialog.getText(self, "Ajouter flux", "Nom :")
        if not ok1:
            return
        url, ok2 = QtWidgets.QInputDialog.getText(self, "Ajouter flux", "URL :")
        if not ok2:
            return
        entry = M3UEntry(name=name, url=url, category=category_item.text(0))
        node = TreeItem([entry.name, entry.url], entry=entry)
        node.setFlags(node.flags() | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsEditable)
        category_item.addChild(node)
        category_item.setExpanded(True)

    def edit_entry(self, item: TreeItem):
        name, ok1 = QtWidgets.QInputDialog.getText(self, "Modifier entrée", "Nom :", text=item.text(0))
        if not ok1:
            return
        url, ok2 = QtWidgets.QInputDialog.getText(self, "Modifier entrée", "URL :", text=item.text(1))
        if not ok2:
            return
        item.setText(0, name)
        item.setText(1, url)
        if hasattr(item, 'entry') and item.entry:
            item.entry.name = name
            item.entry.url = url

    def move_entry_dialog(self, item: TreeItem):
        cats = [self.tree.topLevelItem(i).text(0) for i in range(self.tree.topLevelItemCount())]
        dest, ok = QtWidgets.QInputDialog.getItem(self, "Déplacer vers", "Catégorie :", cats, 0, False)
        if ok and dest:
            parent = item.parent()
            cloned = TreeItem([item.text(0), item.text(1)], entry=item.entry)
            cloned.setFlags(cloned.flags() | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsEditable)
            self._add_category_node(dest).addChild(cloned)
            parent.removeChild(item)

    def on_item_changed(self, item, column):
        # update entry object if inline edit
        if item and item.parent() is not None and isinstance(item, TreeItem) and item.entry:
            item.entry.name = item.text(0)
            item.entry.url = item.text(1)

    def remove_selected(self):
        item = self.tree.currentItem()
        if not item:
            return
        parent = item.parent()
        if parent is None:
            # category
            name = item.text(0)
            if name in DEFAULT_CATEGORIES:
                QtWidgets.QMessageBox.warning(self, "Impossible", "Les catégories par défaut ne peuvent pas être supprimées.")
                return
            confirm = QtWidgets.QMessageBox.question(self, "Supprimer catégorie", f"Supprimer la catégorie '{name}' et toutes ses entrées ?")
            if confirm == QtWidgets.QMessageBox.Yes:
                # save removed urls
                for i in range(item.childCount()):
                    child = item.child(i)
                    self.removed["urls"].append(child.text(1))
                self.removed["categories"].append(name)
                self.save_removed_data()
                self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
        else:
            # entry
            confirm = QtWidgets.QMessageBox.question(self, "Supprimer entrée", f"Supprimer l'entrée '{item.text(0)}' ?")
            if confirm == QtWidgets.QMessageBox.Yes:
                parent.removeChild(item)
                self.removed["urls"].append(item.text(1))
                self.save_removed_data()

    # ---------- Search / Filter (positive/negative with "ou") ----------
    def apply_filter(self, text):
        text = text.strip()
        if text == "":
            # show all
            for i in range(self.tree.topLevelItemCount()):
                cat_item = self.tree.topLevelItem(i)
                cat_item.setHidden(False)
                for j in range(cat_item.childCount()):
                    cat_item.child(j).setHidden(False)
            return

        lowered = text.lower()
        parts = [p.strip() for p in lowered.split('ou')]
        for i in range(self.tree.topLevelItemCount()):
            cat_item = self.tree.topLevelItem(i)
            visible_cat = False
            for j in range(cat_item.childCount()):
                child = cat_item.child(j)
                name = child.text(0).lower()
                url = child.text(1).lower()
                hide = False
                for p in parts:
                    if p == "":
                        continue
                    if p.startswith("!"):
                        pattern = p[1:]
                        if pattern in name or pattern in url:
                            hide = True
                            break
                    else:
                        # positive: if this part is not in name and not in url -> this part fails
                        if p not in name and p not in url:
                            hide = True
                            break
                child.setHidden(hide)
                if not hide:
                    visible_cat = True
            cat_item.setHidden(not visible_cat)

    # ---------- Load / Save M3U ----------
    def load_m3u(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Ouvrir fichier M3U", "", "M3U (*.m3u *.m3u8);;All files (*)")
        if not path:
            return
        self.current_file = path
        entries = self.parse_m3u(Path(path))
        # apply removed lists
        entries = [e for e in entries if e.category not in self.removed["categories"] and e.url not in self.removed["urls"]]
        self.tree.clear()
        for e in entries:
            self.add_row(e)
        self._expand_all_categories()
        self.status.showMessage(f"Loaded {len(entries)} entries from {path}")

    def load_m3u_from_url(self):
        url, ok = QtWidgets.QInputDialog.getText(self, "Charger M3U depuis URL", "Entrez l'URL (http/https) :")
        if not ok or not url:
            return
        url = url.strip()
        if not (url.startswith("http://") or url.startswith("https://")):
            QtWidgets.QMessageBox.warning(self, "URL invalide", "L'URL doit commencer par http:// ou https://")
            return
        try:
            r = requests.get(url, timeout=20)
            r.raise_for_status()
            text = r.text.splitlines()
        except Exception as ex:
            QtWidgets.QMessageBox.critical(self, "Erreur téléchargement", f"Impossible de télécharger : {ex}")
            return
        entries = self.parse_m3u_lines(text)
        entries = [e for e in entries if e.category not in self.removed["categories"] and e.url not in self.removed["urls"]]
        self.tree.clear()
        for e in entries:
            self.add_row(e)
        self._expand_all_categories()
        self.current_file = url
        self.status.showMessage(f"Loaded {len(entries)} entries from URL")

    def save_m3u(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Enregistrer M3U", "playlist_modifiee.m3u", "M3U files (*.m3u *.m3u8);;All files (*)")
        if not path:
            return
        all_entries = []
        for i in range(self.tree.topLevelItemCount()):
            cat = self.tree.topLevelItem(i)
            for j in range(cat.childCount()):
                child = cat.child(j)
                name = child.text(0)
                url = child.text(1)
                entry = M3UEntry(name=name, url=url, category=cat.text(0))
                all_entries.append(entry)
        with open(path, 'w', encoding='utf-8') as f:
            f.write("#EXTM3U\n")
            for e in all_entries:
                f.write(e.to_extinf() + "\n")
                f.write(e.url + "\n")
        self.status.showMessage(f"Saved {len(all_entries)} entries to {path}")

    def parse_m3u(self, path: Path):
        lines = [l.rstrip('\n') for l in path.read_text(encoding='utf-8', errors='replace').splitlines()]
        return self.parse_m3u_lines(lines)

    def parse_m3u_lines(self, lines):
        entries = []
        i = 0
        pending_extinf = None
        while i < len(lines):
            line = lines[i].strip()
            if line.startswith('#EXTINF'):
                pending_extinf = line
                # next non-empty non-comment line is URL
                j = i + 1
                while j < len(lines) and (lines[j].strip() == '' or lines[j].strip().startswith('#') and not lines[j].strip().startswith('#EXTINF')):
                    j += 1
                if j < len(lines):
                    url = lines[j].strip()
                    m = EXTINF_RE.match(pending_extinf)
                    name = m.group(1).strip() if m else url
                    cat = self.category_from_extinf_or_url(pending_extinf, url)
                    entries.append(M3UEntry(name=name, url=url, category=cat, raw_extinf=pending_extinf))
                    i = j
                else:
                    break
            elif line != '' and not line.startswith('#'):
                url = line
                entries.append(M3UEntry(name=url, url=url, category=self.auto_category_for_url(url)))
            i += 1
        return entries

    def category_from_extinf_or_url(self, extinf, url):
        if extinf:
            gm = GROUP_RE.search(extinf)
            if gm:
                cat = gm.group(1)
                return cat
        return self.auto_category_for_url(url)

    def auto_category_for_url(self, url):
        url_low = url.lower()
        if '/movie/' in url_low or '/movies/' in url_low or 'type=movie' in url_low or 'film' in url_low:
            return 'Movies'
        if '/series/' in url_low or '/serie/' in url_low or 'type=series' in url_low or 'serie' in url_low:
            return 'Series'
        return 'Channels'

    def _expand_all_categories(self):
        for i in range(self.tree.topLevelItemCount()):
            self.tree.topLevelItem(i).setExpanded(True)

    # ---------- Removed data ----------
    def save_removed_data(self):
        try:
            with open(REMOVED_FILE, 'w', encoding='utf-8') as f:
                json.dump(self.removed, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def load_removed_data(self):
        try:
            with open(REMOVED_FILE, 'r', encoding='utf-8') as f:
                self.removed = json.load(f)
        except Exception:
            self.removed = {"categories": [], "urls": []}

    # ---------- Filters management ----------
    def load_filters(self):
        try:
            with open(FILTERS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def save_filters(self):
        try:
            with open(FILTERS_FILE, 'w', encoding='utf-8') as f:
                json.dump(self.filters, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def create_filter_dialog(self):
        name, ok = QtWidgets.QInputDialog.getText(self, "Créer filtre", "Nom du filtre :")
        if not ok or not name:
            return
        # ask remove list
        rem_text, ok = QtWidgets.QInputDialog.getText(self, "Catégories à supprimer (CSV)", "Ex: F1, Adultes, XXX")
        if not ok:
            return
        order_text, ok = QtWidgets.QInputDialog.getText(self, "Ordre des catégories (CSV)", "Ex: |EN| F4, Films, Séries")
        if not ok:
            return
        filt = {
            "remove": [s.strip() for s in rem_text.split(",") if s.strip()],
            "order": [s.strip() for s in order_text.split(",") if s.strip()]
        }
        self.filters[name] = filt
        self.save_filters()
        QtWidgets.QMessageBox.information(self, "Filtre créé", f"Filtre '{name}' enregistré.")

    def manage_filters_dialog(self):
        if not self.filters:
            QtWidgets.QMessageBox.information(self, "Aucun filtre", "Aucun filtre enregistré.")
            return
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Gérer les filtres")
        dlg.resize(600, 300)
        layout = QtWidgets.QVBoxLayout(dlg)

        listw = QtWidgets.QListWidget()
        for k in self.filters.keys():
            listw.addItem(k)
        layout.addWidget(listw)

        btns = QtWidgets.QHBoxLayout()
        btn_edit = QtWidgets.QPushButton("Modifier")
        btn_delete = QtWidgets.QPushButton("Supprimer")
        btn_close = QtWidgets.QPushButton("Fermer")
        btns.addWidget(btn_edit)
        btns.addWidget(btn_delete)
        btns.addWidget(btn_close)
        layout.addLayout(btns)

        def edit_selected():
            item = listw.currentItem()
            if not item:
                return
            name = item.text()
            filt = self.filters[name]
            rem_text, ok = QtWidgets.QInputDialog.getText(self, "Catégories à supprimer (CSV)", "Ex: F1, Adultes, XXX", text=", ".join(filt.get("remove", [])))
            if not ok:
                return
            order_text, ok = QtWidgets.QInputDialog.getText(self, "Ordre des catégories (CSV)", "Ex: |EN| F4, Films, Séries", text=", ".join(filt.get("order", [])))
            if not ok:
                return
            self.filters[name] = {
                "remove": [s.strip() for s in rem_text.split(",") if s.strip()],
                "order": [s.strip() for s in order_text.split(",") if s.strip()]
            }
            self.save_filters()
            QtWidgets.QMessageBox.information(self, "Modifié", f"Filtre '{name}' mis à jour.")

        def delete_selected():
            item = listw.currentItem()
            if not item:
                return
            name = item.text()
            confirm = QtWidgets.QMessageBox.question(self, "Supprimer filtre", f"Supprimer le filtre '{name}' ?")
            if confirm == QtWidgets.QMessageBox.Yes:
                del self.filters[name]
                self.save_filters()
                listw.takeItem(listw.currentRow())

        btn_edit.clicked.connect(edit_selected)
        btn_delete.clicked.connect(delete_selected)
        btn_close.clicked.connect(dlg.close)

        dlg.exec_()

    def apply_filter_dialog(self):
        if not self.filters:
            QtWidgets.QMessageBox.information(self, "Aucun filtre", "Aucun filtre enregistré.")
            return
        name, ok = QtWidgets.QInputDialog.getItem(self, "Appliquer filtre", "Choisir un filtre :", list(self.filters.keys()), 0, False)
        if not ok:
            return
        filt = self.filters[name]
        self.execute_filter(filt)
        QtWidgets.QMessageBox.information(self, "Filtre appliqué", f"Filtre '{name}' appliqué à la playlist courante.")

    def execute_filter(self, filt):
        """
        Rebuild the tree from raw data to avoid reusing deleted QTreeWidgetItem objects.
        Steps:
        - extract current categories + children into plain Python structures
        - apply removals
        - apply ordering
        - clear tree and recreate items from data
        """
        # 1) extract data
        categories = []
        for i in range(self.tree.topLevelItemCount()):
            cat_item = self.tree.topLevelItem(i)
            children = []
            for j in range(cat_item.childCount()):
                c = cat_item.child(j)
                children.append((c.text(0), c.text(1)))
            categories.append({"name": cat_item.text(0), "children": children})

        # 2) remove categories matching remove patterns (case-insensitive substring)
        remove_list = [r.lower() for r in filt.get("remove", [])]
        if remove_list:
            categories = [c for c in categories if not any(rem in c["name"].lower() for rem in remove_list)]

        # 3) reorder according to filt["order"]
        order_list = [o.lower() for o in filt.get("order", [])]
        if order_list:
            ordered = []
            used_names = set()
            # add matching categories in order of priorities
            for priority in order_list:
                for c in categories:
                    if priority in c["name"].lower() and c["name"] not in used_names:
                        ordered.append(c)
                        used_names.add(c["name"])
            # then append remaining categories
            for c in categories:
                if c["name"] not in used_names:
                    ordered.append(c)
            categories = ordered

        # 4) rebuild the tree from data (create brand-new QTreeWidgetItem objects)
        self.tree.clear()
        for cat in categories:
            top = QtWidgets.QTreeWidgetItem([cat["name"]])
            top.setFirstColumnSpanned(True)
            top.setFlags(top.flags() | QtCore.Qt.ItemIsDropEnabled | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsEditable)
            self.tree.addTopLevelItem(top)
            for (nm, url) in cat["children"]:
                child = QtWidgets.QTreeWidgetItem([nm, url])
                child.setFlags(child.flags() | QtCore.Qt.ItemIsDragEnabled | QtCore.Qt.ItemIsEditable)
                top.addChild(child)

        self._expand_all_categories()

    def apply_filter_to_other(self):
        if not self.filters:
            QtWidgets.QMessageBox.information(self, "Aucun filtre", "Aucun filtre enregistré.")
            return
        name, ok = QtWidgets.QInputDialog.getItem(self, "Appliquer filtre sur autre fichier", "Choisir un filtre :", list(self.filters.keys()), 0, False)
        if not ok:
            return
        filt = self.filters[name]

        # Ask source (file or URL)
        src_type, ok = QtWidgets.QInputDialog.getItem(self, "Source", "Charger depuis :", ["Fichier local", "URL"], 0, False)
        if not ok:
            return
        if src_type == "Fichier local":
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Ouvrir fichier M3U", "", "M3U (*.m3u *.m3u8);;All files (*)")
            if not path:
                return
            entries = self.parse_m3u(Path(path))
        else:
            url, ok = QtWidgets.QInputDialog.getText(self, "URL", "Entrez l'URL :")
            if not ok or not url:
                return
            try:
                r = requests.get(url, timeout=20)
                r.raise_for_status()
                lines = r.text.splitlines()
                entries = self.parse_m3u_lines(lines)
            except Exception as ex:
                QtWidgets.QMessageBox.critical(self, "Erreur", f"Impossible de charger l'URL: {ex}")
                return

        # Build a temporary plain-data structure, apply filter, then save
        temp_categories = {}
        for e in entries:
            temp_categories.setdefault(e.category, []).append((e.name, e.url))

        # apply removals
        for rem in filt.get("remove", []):
            for catname in list(temp_categories.keys()):
                if rem.lower() in catname.lower():
                    temp_categories.pop(catname, None)

        # reorder categories according to order
        ordered_cat_names = []
        for priority in filt.get("order", []):
            for catname in list(temp_categories.keys()):
                if priority.lower() in catname.lower() and catname not in ordered_cat_names:
                    ordered_cat_names.append(catname)
        # append remaining
        for catname in list(temp_categories.keys()):
            if catname not in ordered_cat_names:
                ordered_cat_names.append(catname)

        # reassemble lines
        new_lines = ["#EXTM3U\n"]
        for catname in ordered_cat_names:
            for nm, url in temp_categories.get(catname, []):
                new_lines.append(f"#EXTINF:-1,{nm}\n")
                new_lines.append(f"{url}\n")

        # Save to file
        out_path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Enregistrer le résultat", "playlist_filtered.m3u", "M3U files (*.m3u *.m3u8);;All files (*)")
        if out_path:
            try:
                with open(out_path, 'w', encoding='utf-8') as f:
                    f.writelines(new_lines)
                QtWidgets.QMessageBox.information(self, "Succès", f"Playlist filtrée sauvegardée dans {out_path}")
            except Exception as ex:
                QtWidgets.QMessageBox.critical(self, "Erreur", f"Impossible d'enregistrer : {ex}")

    def count_entries(self):
        total = 0
        for i in range(self.tree.topLevelItemCount()):
            total += self.tree.topLevelItem(i).childCount()
        return total


def main():
    app = QtWidgets.QApplication(sys.argv)
    win = M3UEditor()
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
