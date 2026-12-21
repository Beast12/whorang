/**
 * persons.js — Loaded globally for nav badge polling.
 * Also contains all Persons page tab/action logic (runs only when #persons-tabs exists).
 */

// ── Nav badge polling ────────────────────────────────────────────────────────

(function () {
    var badgeEl = null;
    var frEnabled = null; // null = unchecked, true/false = result

    function updateBadge() {
        if (frEnabled === false) return;
        fetch('api/face-crops?count_only=true')
            .then(function (r) { return r.json(); })
            .then(function (data) {
                badgeEl = badgeEl || document.getElementById('unrecognised-count');
                if (!badgeEl) return;
                var n = data.count || 0;
                if (n > 0) {
                    badgeEl.textContent = n;
                    badgeEl.style.display = 'inline-block';
                } else {
                    badgeEl.style.display = 'none';
                }
            })
            .catch(function () {});
    }

    function checkStatusThenPoll() {
        fetch('api/face-recognition/status')
            .then(function (r) { return r.json(); })
            .then(function (data) {
                frEnabled = !!data.enabled;
                if (frEnabled) {
                    updateBadge();
                    setInterval(updateBadge, 30000);
                }
            })
            .catch(function () {});
    }

    document.addEventListener('DOMContentLoaded', checkStatusThenPoll);
})();

// ── Persons page logic ───────────────────────────────────────────────────────
// Only runs when the two-tab layout is present on /persons.

document.addEventListener('DOMContentLoaded', function () {
    if (!document.getElementById('persons-tabs')) return;

    // ── Tab switching ──────────────────────────────────────────────────────
    var tabs = document.querySelectorAll('[data-tab]');
    var panes = document.querySelectorAll('[data-pane]');

    function showTab(name) {
        tabs.forEach(function (t) {
            var active = t.dataset.tab === name;
            t.style.color = active ? 'var(--primary, #38bdf8)' : '#888';
            t.style.borderBottom = active ? '2px solid var(--primary, #38bdf8)' : '2px solid transparent';
        });
        panes.forEach(function (p) {
            p.style.display = p.dataset.pane === name ? '' : 'none';
        });
        if (name === 'unrecognised') loadCrops();
    }

    tabs.forEach(function (t) {
        t.addEventListener('click', function () { showTab(t.dataset.tab); });
    });
    showTab(new URLSearchParams(location.search).get('tab') || 'known');

    // ── Inline rename ──────────────────────────────────────────────────────
    document.addEventListener('click', function (e) {
        if (!e.target.classList.contains('rename-btn')) return;
        var pid = e.target.dataset.personId;
        var nameEl = document.getElementById('person-name-' + pid);
        var input = document.createElement('input');
        input.value = nameEl.textContent.trim();
        input.style.cssText = 'font-size:13px;font-weight:600;border:1px solid #38bdf8;' +
            'background:#111;color:#e5e7eb;border-radius:4px;padding:1px 4px;width:100px';
        nameEl.replaceWith(input);
        input.focus();
        function save() {
            var newName = input.value.trim();
            if (!newName) { input.replaceWith(nameEl); return; }
            fetch('api/persons/' + pid, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: newName }),
            })
                .then(function (r) { return r.json(); })
                .then(function (data) {
                    nameEl.textContent = data.name;
                    input.replaceWith(nameEl);
                })
                .catch(function () { input.replaceWith(nameEl); });
        }
        input.addEventListener('blur', save);
        input.addEventListener('keydown', function (ev) {
            if (ev.key === 'Enter') save();
            if (ev.key === 'Escape') input.replaceWith(nameEl);
        });
    });

    // ── Delete person ──────────────────────────────────────────────────────
    window.deletePerson = function (personId, name) {
        if (!confirm('Remove ' + name + ' from known persons?')) return;
        fetch('api/persons/' + personId, { method: 'DELETE' })
            .then(function (r) {
                if (r.ok) {
                    var card = document.getElementById('person-card-' + personId);
                    if (card) card.closest('.col-sm-6, .col-md-4, [id^=person-card-]')
                        ? card.closest('[id^=person-card-]').parentElement.remove()
                        : card.remove();
                    location.reload();
                } else {
                    r.json().then(function (d) { alert('Error: ' + (d.detail || 'Unknown')); });
                }
            });
    };

    // ── Delete sample ──────────────────────────────────────────────────────
    window.deleteSample = function (personId, embId) {
        if (!confirm('Remove this sample?')) return;
        fetch('api/persons/' + personId + '/samples/' + embId, { method: 'DELETE' })
            .then(function (r) {
                if (r.ok) {
                    // Refresh modal if open for this person, otherwise reload
                    if (_modalPersonId === personId) {
                        loadModalSamples(personId);
                    } else {
                        location.reload();
                    }
                } else {
                    r.json().then(function (d) { alert('Error: ' + (d.detail || 'Unknown')); });
                }
            });
    };

    // ── Person detail modal ────────────────────────────────────────────────
    var _modalPersonId = null;
    var _modalBsInstance = null;

    window.openPersonDetail = function (personId, name) {
        _modalPersonId = personId;
        var el = document.getElementById('person-detail-modal');
        if (!el) return;
        document.getElementById('modal-person-name').textContent = name;
        document.getElementById('modal-sample-count').textContent = '';
        document.getElementById('modal-samples-grid').innerHTML = '';
        document.getElementById('modal-samples-grid').style.display = 'grid';
        document.getElementById('modal-no-samples').style.display = 'none';
        document.getElementById('modal-loading').style.display = '';
        document.getElementById('modal-add-sample-btn').onclick = function () { addSampleFromModal(personId); };
        _modalBsInstance = _modalBsInstance || new bootstrap.Modal(el);
        _modalBsInstance.show();
        loadModalSamples(personId);
    };

    function loadModalSamples(personId) {
        var grid = document.getElementById('modal-samples-grid');
        var noSamples = document.getElementById('modal-no-samples');
        var loading = document.getElementById('modal-loading');
        var countEl = document.getElementById('modal-sample-count');
        if (!grid) return;
        if (loading) loading.style.display = '';
        grid.innerHTML = '';

        fetch('api/persons/' + personId)
            .then(function (r) { return r.json(); })
            .then(function (data) {
                if (loading) loading.style.display = 'none';
                var p = (data.persons || []).find(function (x) { return x.id === personId; });
                if (!p) return;
                var samples = p.samples || [];
                if (countEl) countEl.textContent = samples.length + ' sample' + (samples.length !== 1 ? 's' : '');
                if (samples.length === 0) {
                    grid.style.display = 'none';
                    if (noSamples) noSamples.style.display = '';
                    return;
                }
                grid.style.display = 'grid';
                if (noSamples) noSamples.style.display = 'none';
                samples.forEach(function (s) {
                    var item = document.createElement('div');
                    item.style.cssText = 'position:relative';
                    var date = s.created_at
                        ? '<div style="font-size:10px;color:#666;margin-top:4px;text-align:center">' +
                          new Date(s.created_at).toLocaleDateString() + '</div>'
                        : '';
                    item.innerHTML =
                        '<img src="' + s.thumbnail_path + '" ' +
                        'style="width:100%;aspect-ratio:1;object-fit:cover;border-radius:6px;border:1px solid #38bdf840" ' +
                        'onerror="this.style.background=\'#333\'">' +
                        '<button onclick="deleteSample(' + personId + ',' + s.id + ')" ' +
                        'style="position:absolute;top:4px;right:4px;background:#33333380;border:none;' +
                        'border-radius:50%;width:22px;height:22px;font-size:11px;color:#fff;cursor:pointer;' +
                        'display:flex;align-items:center;justify-content:center" title="Remove sample">✕</button>' +
                        date;
                    grid.appendChild(item);
                });
                // Also sync the inline card strip
                var cardStrip = document.getElementById('sample-strip-' + personId);
                var cardCount = document.getElementById('sample-count-' + personId);
                if (cardCount) cardCount.textContent = samples.length + ' sample' + (samples.length !== 1 ? 's' : '');
                if (cardStrip) {
                    cardStrip.innerHTML = '';
                    samples.forEach(function (s) {
                        var wrap = document.createElement('div');
                        wrap.style.cssText = 'position:relative';
                        wrap.innerHTML =
                            '<img src="' + s.thumbnail_path + '" ' +
                            'style="width:34px;height:34px;border-radius:4px;border:1px solid #38bdf860;object-fit:cover" ' +
                            'onerror="this.style.background=\'#333\'">' +
                            '<div onclick="deleteSample(' + personId + ',' + s.id + ')" ' +
                            'style="position:absolute;top:-4px;right:-4px;background:#333;border-radius:50%;' +
                            'width:14px;height:14px;font-size:9px;display:flex;align-items:center;' +
                            'justify-content:center;cursor:pointer;color:#aaa">✕</div>';
                        cardStrip.appendChild(wrap);
                    });
                    // Add sample button
                    var addBtn = document.createElement('div');
                    addBtn.onclick = function () { addSampleFromModal(personId); };
                    addBtn.style.cssText = 'width:34px;height:34px;border-radius:4px;border:1px dashed #38bdf860;' +
                        'display:flex;align-items:center;justify-content:center;color:#38bdf8;font-size:18px;cursor:pointer';
                    addBtn.textContent = '+';
                    cardStrip.appendChild(addBtn);
                }
            })
            .catch(function () {
                if (loading) loading.style.display = 'none';
                grid.innerHTML = '<p style="color:#f87171;font-size:12px;grid-column:1/-1">Error loading samples</p>';
            });
    }

    function addSampleFromModal(personId) {
        var input = document.createElement('input');
        input.type = 'file';
        input.accept = 'image/*';
        input.addEventListener('change', function () {
            if (!input.files[0]) return;
            var fd = new FormData();
            fd.append('image', input.files[0]);
            fetch('api/persons/' + personId + '/samples', { method: 'POST', body: fd })
                .then(function (r) {
                    if (r.ok) loadModalSamples(personId);
                    else r.json().then(function (d) { alert('Error: ' + (d.detail || 'Unknown')); });
                });
        });
        input.click();
    }

    // ── Add sample ─────────────────────────────────────────────────────────
    window.addSample = function (personId) {
        var input = document.createElement('input');
        input.type = 'file';
        input.accept = 'image/*';
        input.addEventListener('change', function () {
            if (!input.files[0]) return;
            var fd = new FormData();
            fd.append('image', input.files[0]);
            fetch('api/persons/' + personId + '/samples', { method: 'POST', body: fd })
                .then(function (r) {
                    if (r.ok) location.reload();
                    else r.json().then(function (d) {
                        alert('Error: ' + (d.detail || 'Unknown'));
                    });
                });
        });
        input.click();
    };

    // ── Add new person ─────────────────────────────────────────────────────
    window.addPerson = function () {
        var name = (document.getElementById('new-person-name') || {}).value || '';
        var photo = (document.getElementById('new-person-photo') || {}).files;
        var status = document.getElementById('add-person-status');
        name = name.trim();
        if (!name) { if (status) status.innerHTML = '<span style="color:var(--red)">Enter a name.</span>'; return; }
        if (!photo || !photo[0]) { if (status) status.innerHTML = '<span style="color:var(--red)">Select a photo.</span>'; return; }
        var fd = new FormData();
        fd.append('name', name);
        fd.append('image', photo[0]);
        fetch('api/persons', { method: 'POST', body: fd })
            .then(function (r) {
                if (r.ok) location.reload();
                else r.json().then(function (d) {
                    if (status) status.innerHTML = '<span style="color:var(--red)">Error: ' + (d.detail || 'Unknown') + '</span>';
                });
            });
    };

    // ── Unrecognised crops tab ─────────────────────────────────────────────
    var selectedCropIds = new Set();
    var currentCropIds = [];
    var batchInFlight = false;
    var EMPTY_CROPS_HTML = '<p style="color:#666;font-size:13px;grid-column:1/-1">No unrecognised faces — great!</p>';

    function goToUnrecognisedTab() {
        location.href = location.pathname + '?tab=unrecognised';
    }

    function loadCrops() {
        fetch('api/face-crops?dismissed=false')
            .then(function (r) { return r.json(); })
            .then(function (data) { renderCrops(data.crops || []); })
            .catch(function () {});
    }

    function updateSelectionUI() {
        var count = selectedCropIds.size;
        var panel = document.getElementById('crop-action-panel');
        if (panel) panel.style.display = count > 0 ? '' : 'none';
        var title = document.getElementById('crop-action-title');
        if (title) {
            title.textContent = count === 1
                ? 'Assign this face to:'
                : 'Assign ' + count + ' selected faces to:';
        }
        var countEl = document.getElementById('crop-selected-count');
        if (countEl) countEl.textContent = count + ' selected';
        var clearBtn = document.getElementById('crop-clear-selection-btn');
        if (clearBtn) clearBtn.style.display = count > 0 ? '' : 'none';
        var selectAll = document.getElementById('crop-select-all');
        if (selectAll) {
            selectAll.checked = count > 0 && count === currentCropIds.length;
            selectAll.indeterminate = count > 0 && count < currentCropIds.length;
            selectAll.disabled = currentCropIds.length === 0;
        }
    }

    function setCropCardSelected(cropId, selected) {
        var el = document.getElementById('crop-' + cropId);
        if (!el) return;
        el.style.border = selected ? '2px solid #38bdf8' : '1px solid #333';
        var check = el.querySelector('.crop-check');
        if (check) {
            check.style.background = selected ? '#38bdf8' : 'rgba(0,0,0,.55)';
            check.style.color = selected ? '#111' : 'transparent';
        }
    }

    function toggleCropSelection(cropId) {
        if (selectedCropIds.has(cropId)) selectedCropIds.delete(cropId);
        else selectedCropIds.add(cropId);
        setCropCardSelected(cropId, selectedCropIds.has(cropId));
        updateSelectionUI();
    }

    window.toggleSelectAllCrops = function (checked) {
        selectedCropIds.clear();
        if (checked) {
            currentCropIds.forEach(function (id) { selectedCropIds.add(id); });
        }
        currentCropIds.forEach(function (id) { setCropCardSelected(id, checked); });
        updateSelectionUI();
    };

    window.clearCropSelection = function () {
        selectedCropIds.clear();
        currentCropIds.forEach(function (id) { setCropCardSelected(id, false); });
        updateSelectionUI();
    };

    function renderCrops(crops) {
        var grid = document.getElementById('crops-grid');
        var toolbar = document.getElementById('crop-toolbar');
        var panel = document.getElementById('crop-action-panel');
        if (!grid) return;
        grid.innerHTML = '';
        currentCropIds = [];
        selectedCropIds.clear();
        if (crops.length === 0) {
            grid.innerHTML = EMPTY_CROPS_HTML;
            if (toolbar) toolbar.style.display = 'none';
            if (panel) panel.style.display = 'none';
            updateSelectionUI();
            return;
        }
        if (toolbar) toolbar.style.display = 'flex';
        crops.forEach(function (crop) {
            currentCropIds.push(crop.id);
            var div = document.createElement('div');
            div.style.cssText = 'background:#1c1c1f;border-radius:8px;border:1px solid #333;overflow:hidden;cursor:pointer;position:relative';
            div.id = 'crop-' + crop.id;
            var ts = (crop.event_timestamp || crop.created_at || '').slice(0, 16).replace('T', ' ');
            div.innerHTML =
                '<div class="crop-check" style="position:absolute;top:6px;right:6px;width:22px;height:22px;' +
                'border-radius:50%;border:2px solid #38bdf8;background:rgba(0,0,0,.55);color:transparent;' +
                'display:flex;align-items:center;justify-content:center;font-size:13px;font-weight:700;' +
                'box-sizing:border-box;pointer-events:none">✓</div>' +
                '<img src="' + crop.image_path + '" style="width:100%;aspect-ratio:1;object-fit:cover;display:block" ' +
                'onerror="this.style.background=\'#333\'">' +
                '<div style="padding:4px 6px;font-size:10px;color:#888">' + ts + '</div>';
            div.addEventListener('click', function () { toggleCropSelection(crop.id); });
            grid.appendChild(div);
        });
        updateSelectionUI();
    }

    function submitCropBatch(payload) {
        if (batchInFlight || selectedCropIds.size === 0) return;
        batchInFlight = true;
        payload.crop_ids = Array.from(selectedCropIds);
        fetch('api/face-crops/batch', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        })
            .then(function (r) {
                return r.json().then(function (data) {
                    if (!r.ok) throw new Error(data.detail || 'Unknown error');
                    return data;
                });
            })
            .then(function (data) {
                batchInFlight = false;
                var errors = data.errors || [];
                if (data.updated > 0) {
                    if (errors.length) {
                        alert('Updated ' + data.updated + ' face(s), but ' + errors.length +
                              ' failed: ' + (errors[0].error || 'Unknown error'));
                    }
                    goToUnrecognisedTab();
                } else if (errors.length) {
                    alert('Error: ' + (errors[0].error || 'Unknown error'));
                } else {
                    goToUnrecognisedTab();
                }
            })
            .catch(function (e) {
                batchInFlight = false;
                alert('Error: ' + e.message);
            });
    }

    window.assignCropToPerson = function (personId) {
        if (selectedCropIds.size === 0) return;
        submitCropBatch({ action: 'assign', person_id: personId });
    };

    window.assignCropNewPerson = function () {
        var name = (document.getElementById('new-crop-name') || {}).value || '';
        name = name.trim();
        if (!name || selectedCropIds.size === 0) return;
        submitCropBatch({ action: 'assign', name: name });
    };

    window.dismissCrop = function () {
        if (selectedCropIds.size === 0) return;
        var count = selectedCropIds.size;
        if (!confirm('Dismiss ' + count + ' selected face' + (count === 1 ? '' : 's') + '?')) return;
        submitCropBatch({ action: 'dismiss' });
    };
});
