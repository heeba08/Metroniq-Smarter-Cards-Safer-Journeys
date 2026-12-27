// Metroniq — Frontend Interactions

document.addEventListener('DOMContentLoaded', function () {
    // Sidebar toggle
    const sidebar = document.getElementById('sidebar');
    const toggle = document.getElementById('sidebarToggle');
    const overlay = document.getElementById('sidebarOverlay');
    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || '';

    const root = document.documentElement;
    const themeToggle = document.getElementById('themeToggle');
    const themeToggleIcon = document.getElementById('themeToggleIcon');
    const themeToggleLabel = document.getElementById('themeToggleLabel');
    const languageSelect = document.getElementById('languageSelect');
    const preferenceSaveStatus = document.getElementById('preferenceSaveStatus');
    const isAuthenticated = root.dataset.userAuthenticated === 'true';
    const localizedThemeLabels = {
        en: ['Light mode', 'Dark mode'],
        kn: ['ಲೈಟ್ ಮೋಡ್', 'ಡಾರ್ಕ್ ಮೋಡ್'],
        hi: ['लाइट मोड', 'डार्क मोड']
    };

    let activeTheme = root.dataset.theme || 'dark';
    let activeLanguage = root.dataset.language || 'en';
    let preferenceSaveQueue = Promise.resolve();
    if (!isAuthenticated) {
        try {
            activeTheme = localStorage.getItem('metroniq-theme') || activeTheme;
            activeLanguage = localStorage.getItem('metroniq-language') || activeLanguage;
        } catch (error) {
            if (preferenceSaveStatus) {
                preferenceSaveStatus.textContent = 'Browser storage is unavailable; your preference may not persist.';
                preferenceSaveStatus.classList.add('preference-save-error');
            }
        }
    }

    function renderPreferences() {
        root.dataset.theme = activeTheme;
        root.dataset.language = activeLanguage;
        root.setAttribute('data-bs-theme', activeTheme);
        root.lang = activeLanguage;
        if (languageSelect) languageSelect.value = activeLanguage;
        if (themeToggle) {
            const labels = localizedThemeLabels[activeLanguage] || localizedThemeLabels.en;
            const label = activeTheme === 'dark' ? labels[0] : labels[1];
            themeToggle.setAttribute('aria-label', label);
            if (themeToggleLabel) themeToggleLabel.textContent = label;
            if (themeToggleIcon) {
                themeToggleIcon.className = activeTheme === 'dark' ? 'bi bi-sun' : 'bi bi-moon-stars';
            }
        }
        if (window.metroniqTranslate) window.metroniqTranslate(activeLanguage);
    }

    function savePreferences() {
        try {
            localStorage.setItem('metroniq-theme', activeTheme);
            localStorage.setItem('metroniq-language', activeLanguage);
        } catch (error) {
            if (preferenceSaveStatus) {
                preferenceSaveStatus.textContent = 'Browser storage is unavailable; your preference may not persist.';
                preferenceSaveStatus.classList.add('preference-save-error');
            }
        }
        if (!isAuthenticated) return;

        const preferenceSnapshot = { theme: activeTheme, language: activeLanguage };
        preferenceSaveQueue = preferenceSaveQueue.then(function () {
            return fetch('/preferences', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': csrfToken
                },
                body: JSON.stringify(preferenceSnapshot)
            });
        }).then(function (response) {
            if (!response.ok) throw new Error('Preference update rejected: ' + response.status);
            if (preferenceSaveStatus) {
                preferenceSaveStatus.textContent = '';
                preferenceSaveStatus.classList.remove('preference-save-error');
            }
        }).catch(function () {
            if (preferenceSaveStatus) {
                preferenceSaveStatus.textContent = 'Could not save your preference to your account.';
                preferenceSaveStatus.classList.add('preference-save-error');
            }
        });
    }

    renderPreferences();
    if (themeToggle) {
        themeToggle.addEventListener('click', function () {
            activeTheme = activeTheme === 'dark' ? 'light' : 'dark';
            renderPreferences();
            savePreferences();
        });
    }
    if (languageSelect) {
        languageSelect.addEventListener('change', function () {
            activeLanguage = languageSelect.value;
            renderPreferences();
            savePreferences();
        });
    }

    const qrPreviewModal = document.getElementById('qrCodePreviewModal');
    const qrPreviewImage = document.getElementById('qrCodePreviewImage');
    if (qrPreviewModal && qrPreviewImage) {
        qrPreviewModal.addEventListener('show.bs.modal', function (event) {
            const trigger = event.relatedTarget;
            const ticketQr = trigger && trigger.querySelector('.ticket-qr-image');
            if (!ticketQr) return;
            qrPreviewImage.src = ticketQr.currentSrc || ticketQr.src;
            qrPreviewImage.alt = ticketQr.alt;
        });
        qrPreviewModal.addEventListener('hidden.bs.modal', function () {
            qrPreviewImage.removeAttribute('src');
            qrPreviewImage.alt = 'Ticket QR code';
        });
    }

    if (toggle && sidebar) {
        toggle.addEventListener('click', function () {
            sidebar.classList.toggle('active');
            if (overlay) overlay.classList.toggle('active');
        });
    }
    if (overlay) {
        overlay.addEventListener('click', function () {
            sidebar.classList.remove('active');
            overlay.classList.remove('active');
        });
    }

    // Auto-dismiss toasts
    document.querySelectorAll('.toast.show').forEach(function (toast) {
        setTimeout(function () {
            const bsToast = bootstrap.Toast.getInstance(toast) || new bootstrap.Toast(toast);
            bsToast.hide();
        }, 5000);
    });

    // Mark all notifications read
    const markAllBtn = document.getElementById('markAllRead');
    if (markAllBtn) {
        markAllBtn.addEventListener('click', function () {
            fetch('/notifications/read-all', { method: 'POST', headers: { 'X-CSRF-Token': csrfToken } })
                .then(function (r) { return r.json(); })
                .then(function () { location.reload(); });
        });
    }

    // Mark individual notification read
    document.querySelectorAll('.notif-full-item.unread').forEach(function (item) {
        item.addEventListener('click', function () {
            const id = this.dataset.id;
            fetch('/notifications/' + id + '/read', { method: 'POST', headers: { 'X-CSRF-Token': csrfToken } })
                .then(function (r) { return r.json(); })
                .then(function () {
                    item.classList.remove('unread');
                    const dot = item.querySelector('.unread-dot');
                    if (dot) dot.remove();
                });
        });
    });

    // Unread notification dot in topbar
    fetch('/api/notifications/unread-count')
        .then(function (r) { return r.json(); })
        .then(function (data) {
            const dot = document.getElementById('topbarNotifDot');
            if (dot && data.count > 0) dot.style.display = 'block';
        })
        .catch(function () {});

    // PIN input — digits only
    const pinInput = document.getElementById('pinInput');
    if (pinInput) {
        pinInput.addEventListener('input', function () {
            this.value = this.value.replace(/[^0-9]/g, '');
        });
    }

    document.querySelectorAll('input[inputmode="numeric"][maxlength="4"]').forEach(function (input) {
        input.addEventListener('input', function () {
            this.value = this.value.replace(/[^0-9]/g, '');
        });
    });

    // Prevent duplicate transfer submissions from the same form instance.
    document.querySelectorAll('form[action*="/transfer-to-wallet"]').forEach(function (form) {
        form.addEventListener('submit', function () {
            const button = form.querySelector('[data-transfer-submit]');
            if (button) {
                button.disabled = true;
                button.textContent = 'Transferring…';
            }
        });
    });

    document.querySelectorAll('[data-recharge-form]').forEach(function (form) {
        const submitButton = form.querySelector('[data-recharge-submit]');

        form.querySelectorAll('[data-recharge-amount]').forEach(function (button) {
            button.addEventListener('click', function () {
                form.querySelector('[name="amount"]').value = button.dataset.rechargeAmount;
            });
        });

        form.addEventListener('submit', function () {
            submitButton.disabled = true;
            submitButton.innerHTML = '<i class="bi bi-arrow-repeat"></i> Opening demo payment…';
        });
    });

    document.querySelectorAll('[data-demo-pin-form]').forEach(function (form) {
        const input = form.querySelector('[name="demo_pin"]');
        const dots = Array.from(form.querySelectorAll('[data-pin-dot]'));
        const submitButton = form.querySelector('[data-demo-pay-submit]');

        function updateDots() {
            dots.forEach(function (dot, index) {
                dot.classList.toggle('filled', index < input.value.length);
            });
        }

        input.addEventListener('input', function () {
            input.value = input.value.replace(/[^0-9]/g, '').slice(0, 6);
            updateDots();
        });

        form.querySelectorAll('[data-demo-key]').forEach(function (button) {
            button.addEventListener('click', function () {
                if (input.value.length < 6) {
                    input.value += button.dataset.demoKey;
                    updateDots();
                }
            });
        });

        const deleteButton = form.querySelector('[data-demo-delete]');
        deleteButton.addEventListener('click', function () {
            input.value = input.value.slice(0, -1);
            updateDots();
        });

        form.addEventListener('submit', function (event) {
            if (input.value.length !== 6) {
                event.preventDefault();
                input.focus();
                return;
            }
            submitButton.disabled = true;
            submitButton.innerHTML = '<i class="bi bi-arrow-repeat"></i> Verifying demo payment…';
        });
    });

    const paidDemoPayment = document.querySelector('[data-payment-state="paid"]');
    if (paidDemoPayment) {
        window.setTimeout(function () {
            const processing = paidDemoPayment.querySelector('[data-payment-processing]');
            const success = paidDemoPayment.querySelector('[data-payment-success]');
            if (processing && success) {
                processing.classList.add('d-none');
                success.classList.remove('d-none');
            }
        }, 1100);
    }

    document.querySelectorAll('[data-confirm-wallet-transfer]').forEach(function (link) {
        link.addEventListener('click', function (event) {
            const amount = link.dataset.transferBalance;
            if (!confirmModal('Transfer the remaining balance of ₹' + amount + ' to your wallet? You will verify your PIN on the next screen.')) {
                event.preventDefault();
            }
        });
    });

    const fromStation = document.getElementById('fromStation');
    const toStation = document.getElementById('toStation');
    const summary = document.getElementById('journeySummary');
    if (fromStation && toStation && summary) {
        const summaryFrom = document.getElementById('journeySummaryFrom');
        const summaryTo = document.getElementById('journeySummaryTo');
        const summaryFare = document.getElementById('journeySummaryFare');
        const minimumFare = Number(summary.dataset.minimumFare);

        function updateJourneySummary() {
            const sameStation = fromStation.value !== '' && fromStation.value === toStation.value;
            fromStation.setCustomValidity(sameStation ? 'Choose a different destination station.' : '');
            toStation.setCustomValidity(sameStation ? 'Choose a different destination station.' : '');

            summaryFrom.textContent = fromStation.value || 'Not selected';
            summaryTo.textContent = toStation.value || 'Not selected';
            if (!fromStation.value || !toStation.value || sameStation) {
                summaryFare.textContent = '—';
                return;
            }

            const fromOrder = Number(fromStation.selectedOptions[0].dataset.order);
            const toOrder = Number(toStation.selectedOptions[0].dataset.order);
            summaryFare.textContent = '₹' + Math.max(minimumFare, Math.abs(fromOrder - toOrder));
        }

        fromStation.addEventListener('change', updateJourneySummary);
        toStation.addEventListener('change', updateJourneySummary);
        updateJourneySummary();
    }

    const ticketFrom = document.getElementById('ticketFromStation');
    const ticketTo = document.getElementById('ticketToStation');
    const ticketSummary = document.getElementById('ticketFareSummary');
    const ticketFare = document.getElementById('ticketFare');
    if (ticketFrom && ticketTo && ticketSummary && ticketFare) {
        function updateTicketFare() {
            const sameStation = ticketFrom.value !== '' && ticketFrom.value === ticketTo.value;
            ticketFrom.setCustomValidity(sameStation ? 'Choose a different destination station.' : '');
            ticketTo.setCustomValidity(sameStation ? 'Choose a different destination station.' : '');
            if (!ticketFrom.value || !ticketTo.value || sameStation) {
                ticketFare.textContent = '—';
                return;
            }
            const fromOrder = Number(ticketFrom.selectedOptions[0].dataset.order);
            const toOrder = Number(ticketTo.selectedOptions[0].dataset.order);
            ticketFare.textContent = '₹' + Math.max(
                Number(ticketSummary.dataset.minimumFare),
                Math.abs(fromOrder - toOrder)
            ).toFixed(2);
        }
        ticketFrom.addEventListener('change', updateTicketFare);
        ticketTo.addEventListener('change', updateTicketFare);
        updateTicketFare();
    }

    const scannerElement = document.getElementById('ticketScanner');
    if (scannerElement) {
        const startButton = document.getElementById('startTicketScanner');
        const stopButton = document.getElementById('stopTicketScanner');
        const validateButton = document.getElementById('validateTicketButton');
        const payloadInput = document.getElementById('ticketQrPayload');
        const result = document.getElementById('ticketValidationResult');
        const scanner = typeof Html5Qrcode !== 'undefined' ? new Html5Qrcode('ticketScanner') : null;
        let validationInProgress = false;

        async function validateTicket(payload) {
            if (validationInProgress || !payload) return;
            validationInProgress = true;
            result.textContent = 'Validating ticket…';
            result.className = 'ticket-validation-result mt-3';
            try {
                const response = await fetch(window.metroniqTicketValidationUrl, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRF-Token': csrfToken
                    },
                    body: JSON.stringify({ qr_payload: payload })
                });
                const data = await response.json();
                result.textContent = data.message;
                result.classList.add(data.valid ? 'ticket-validation-success' : 'ticket-validation-error');
                if (data.ticket_id) {
                    result.textContent += ' ' + data.ticket_id;
                }
            } catch (error) {
                result.textContent = 'Could not validate ticket. Check the connection and try again.';
                result.classList.add('ticket-validation-error');
            } finally {
                validationInProgress = false;
            }
        }

        if (validateButton) {
            validateButton.addEventListener('click', function () {
                validateTicket(payloadInput.value.trim());
            });
        }
        if (startButton) {
            startButton.addEventListener('click', async function () {
                if (!scanner) {
                    result.textContent = 'Camera scanner is unavailable. Paste the QR ticket text instead.';
                    result.classList.add('ticket-validation-error');
                    return;
                }
                try {
                    await scanner.start(
                        { facingMode: 'environment' },
                        { fps: 10, qrbox: { width: 240, height: 240 } },
                        function (decodedText) {
                            payloadInput.value = decodedText;
                            validateTicket(decodedText);
                        }
                    );
                    startButton.disabled = true;
                    stopButton.disabled = false;
                } catch (error) {
                    result.textContent = 'Camera access failed. Allow camera access or paste the QR ticket text.';
                    result.classList.add('ticket-validation-error');
                }
            });
        }
        if (stopButton && scanner) {
            stopButton.addEventListener('click', async function () {
                if (scanner.isScanning) await scanner.stop();
                startButton.disabled = false;
                stopButton.disabled = true;
            });
        }
    }
});

// Confirm modal helper
function confirmModal(message) {
    return window.confirm(message);
}
