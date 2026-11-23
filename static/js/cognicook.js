document.addEventListener("DOMContentLoaded", () => {
    const buttons = document.querySelectorAll(".btn-neon-primary, .btn-neon-secondary, .btn-danger-soft");

    buttons.forEach((button) => {
        button.classList.add("ready");
    });

    initializeThemeToggle();
    initializePasswordToggles();
    initializeRegisterValidation();
    initializeChangePasswordValidation();
    initializeAccountDeletion();
});

function initializeAccountDeletion() {
    const dialog = document.querySelector("#delete-account-dialog");
    if (!dialog) {
        return;
    }
    const trigger = document.querySelector("#open-delete-account");
    const cancel = document.querySelector("#cancel-delete-account");
    function openDialog() {
        dialog.showModal();
        cancel.focus();
    }
    trigger.addEventListener("click", openDialog);
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
        dialog.querySelector("form").reset();
        trigger.focus();
    });
    if (dialog.dataset.openOnLoad === "true") {
        openDialog();
    }
}

function initializeThemeToggle() {
    const toggle = document.querySelector("#theme-toggle");
    if (!toggle) {
        return;
    }

    const storageKey = "cognicook-theme";
    const allowedThemes = new Set(["dark", "light"]);
    const root = document.documentElement;
    let themeSwitchTimeout = 0;

    function currentTheme() {
        return allowedThemes.has(root.dataset.theme) ? root.dataset.theme : "dark";
    }

    function persistTheme(theme) {
        try {
            window.localStorage.setItem(storageKey, theme);
        } catch (error) {
            // Storage can be unavailable in strict/private browsing contexts.
        }
    }

    function markThemeSwitching() {
        root.classList.add("theme-switching");
        window.clearTimeout(themeSwitchTimeout);
        themeSwitchTimeout = window.setTimeout(() => {
            root.classList.remove("theme-switching");
        }, 280);
    }

    function updateToggleState(theme) {
        const isLight = theme === "light";
        toggle.setAttribute("aria-pressed", String(isLight));
        toggle.setAttribute("aria-label", isLight ? "Switch to dark mode" : "Switch to light mode");
        toggle.title = isLight ? "Switch to dark mode" : "Switch to light mode";
    }

    function applyTheme(theme, shouldPersist = true) {
        if (!allowedThemes.has(theme)) {
            return;
        }

        if (currentTheme() !== theme) {
            markThemeSwitching();
        }

        root.dataset.theme = theme;
        root.dataset.bsTheme = theme;
        updateToggleState(theme);

        if (shouldPersist) {
            persistTheme(theme);
        }
    }

    toggle.addEventListener("click", () => {
        applyTheme(currentTheme() === "light" ? "dark" : "light");
    });

    updateToggleState(currentTheme());

    const colorSchemeQuery = typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-color-scheme: light)")
        : null;
    const handleColorSchemeChange = (event) => {
        let hasStoredTheme = false;
        try {
            hasStoredTheme = allowedThemes.has(window.localStorage.getItem(storageKey));
        } catch (error) {
            hasStoredTheme = false;
        }

        if (hasStoredTheme) {
            return;
        }

        applyTheme(event.matches ? "light" : "dark", false);
    };

    if (colorSchemeQuery?.addEventListener) {
        colorSchemeQuery.addEventListener("change", handleColorSchemeChange);
    } else if (colorSchemeQuery?.addListener) {
        colorSchemeQuery.addListener(handleColorSchemeChange);
    }
}

function initializePasswordToggles() {
    document.querySelectorAll("[data-password-toggle]").forEach((button) => {
        const inputId = button.getAttribute("aria-controls");
        const input = inputId ? document.getElementById(inputId) : null;
        if (!input) {
            return;
        }

        button.addEventListener("click", () => {
            const shouldShow = input.type === "password";
            const label = button.dataset.passwordLabel || "password";
            input.type = shouldShow ? "text" : "password";
            button.setAttribute("aria-pressed", String(shouldShow));
            button.setAttribute("aria-label", `${shouldShow ? "Hide" : "Show"} ${label}`);
        });
    });
}

function passwordValidationMessages(password) {
    const messages = [];
    const length = [...password].length;
    if (length < 8) {
        messages.push("Password must be at least 8 characters long.");
    }
    if (length > 256) {
        messages.push("Password is too long.");
    }
    if (!/\p{Lu}/u.test(password)) {
        messages.push("Password must include at least one uppercase letter.");
    }
    if (!/\p{Nd}/u.test(password)) {
        messages.push("Password must include at least one number.");
    }
    if (!/[\p{P}\p{S}]/u.test(password)) {
        messages.push("Password must include at least one special symbol.");
    }
    return messages;
}

function renderFieldFeedback(input, box, errors, success = "") {
    const invalid = errors.length > 0;
    box.replaceChildren();
    box.classList.toggle("is-visible", invalid || Boolean(success));
    box.classList.toggle("is-valid", !invalid && Boolean(success));
    if (!invalid) {
        input.removeAttribute("aria-invalid");
        box.textContent = success;
        return;
    }

    input.setAttribute("aria-invalid", "true");
    const list = document.createElement("ul");
    errors.forEach((message) => {
        const item = document.createElement("li");
        item.textContent = message;
        list.appendChild(item);
    });
    box.appendChild(list);
}

function initializeChangePasswordValidation() {
    const form = document.querySelector("#change-password-form");
    if (!form) {
        return;
    }

    const current = form.elements.current_password;
    const password = form.elements.new_password;
    const confirmation = form.elements.confirm_password;
    const fields = [current, password, confirmation];
    const feedback = fields.map((field) => document.getElementById(`${field.id}-feedback`));

    function validateCurrent() {
        const errors = current.value ? [] : ["Enter your current password."];
        renderFieldFeedback(current, feedback[0], errors);
        return errors.length === 0;
    }

    function validateNew() {
        const errors = passwordValidationMessages(password.value);
        if (password.value && password.value === current.value) {
            errors.push("New password must be different from your current password.");
        }
        renderFieldFeedback(password, feedback[1], errors, "Length and character requirements met.");
        return errors.length === 0;
    }

    function validateConfirmation() {
        const errors = [];
        if (!confirmation.value) {
            errors.push("Confirm your new password.");
        } else if (confirmation.value !== password.value) {
            errors.push("Passwords do not match.");
        }
        renderFieldFeedback(confirmation, feedback[2], errors, "Passwords match.");
        return errors.length === 0;
    }

    current.addEventListener("input", () => {
        validateCurrent();
        if (password.value) {
            validateNew();
        }
    });
    password.addEventListener("input", () => {
        validateNew();
        if (confirmation.value) {
            validateConfirmation();
        }
    });
    confirmation.addEventListener("input", validateConfirmation);
    form.addEventListener("submit", (event) => {
        const valid = [validateCurrent(), validateNew(), validateConfirmation()];
        const invalidIndex = valid.indexOf(false);
        if (invalidIndex !== -1) {
            event.preventDefault();
            fields[invalidIndex].focus();
        }
    });
    form.querySelector('[aria-invalid="true"]')?.focus();
}

function initializeRegisterValidation() {
    const registerForm = document.querySelector("#register-form");
    if (!registerForm) {
        return;
    }

    const fields = {
        username: registerForm.querySelector("#username"),
        email: registerForm.querySelector("#email"),
        password: registerForm.querySelector("#password"),
        confirm_password: registerForm.querySelector("#confirm_password"),
    };
    const feedback = {
        username: registerForm.querySelector('[data-validation-for="username"]'),
        email: registerForm.querySelector('[data-validation-for="email"]'),
        password: registerForm.querySelector('[data-validation-for="password"]'),
        confirm_password: registerForm.querySelector('[data-validation-for="confirm_password"]'),
    };
    const touched = new Set();
    let submitted = false;

    function isValidEmail(email) {
        const value = email.trim();
        const localPart = value.split("@", 1)[0];
        const domainParts = value.split("@");
        const domain = domainParts[domainParts.length - 1].toLowerCase();
        const knownDomainTypos = new Set(["gmail.co"]);
        const emailPattern = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$/;
        return (
            value.length <= 254
            && !value.includes("..")
            && !localPart.startsWith(".")
            && !localPart.endsWith(".")
            && !knownDomainTypos.has(domain)
            && emailPattern.test(value)
        );
    }

    function messagesFor(fieldName) {
        const username = (fields.username?.value || "").trim();
        const email = (fields.email?.value || "").trim();
        const password = fields.password?.value || "";
        const confirmPassword = fields.confirm_password?.value || "";

        if (fieldName === "username") {
            if (!username) {
                return ["Username is required."];
            }
            if (!/^[A-Za-z0-9_.-]{3,30}$/.test(username)) {
                return ["Use 3 to 30 letters, numbers, dots, hyphens, or underscores."];
            }
            return [];
        }

        if (fieldName === "email") {
            if (!email) {
                return ["Email address is required."];
            }
            return isValidEmail(email) ? [] : ["Enter a valid email address."];
        }

        if (fieldName === "password") {
            return passwordValidationMessages(password);
        }

        if (fieldName === "confirm_password") {
            if (!confirmPassword) {
                return ["Confirm your password."];
            }
            return password === confirmPassword ? [] : ["Passwords do not match."];
        }

        return [];
    }

    function renderFeedback(fieldName, messages) {
        const input = fields[fieldName];
        const box = feedback[fieldName];
        if (!input || !box) {
            return;
        }

        renderFieldFeedback(input, box, submitted || touched.has(fieldName) ? messages : []);
    }

    function validateField(fieldName) {
        const messages = messagesFor(fieldName);
        renderFeedback(fieldName, messages);
        return messages;
    }

    function validateForm() {
        return Object.keys(fields).flatMap((fieldName) => validateField(fieldName));
    }

    Object.entries(fields).forEach(([fieldName, input]) => {
        input?.addEventListener("input", () => {
            touched.add(fieldName);
            validateField(fieldName);

            if (fieldName === "password" && (touched.has("confirm_password") || submitted)) {
                validateField("confirm_password");
            }
        });

        input?.addEventListener("blur", () => {
            touched.add(fieldName);
            validateField(fieldName);
        });
    });

    registerForm.addEventListener("submit", (event) => {
        submitted = true;
        Object.keys(fields).forEach((fieldName) => touched.add(fieldName));
        if (validateForm().length) {
            event.preventDefault();
        }
    });
}
