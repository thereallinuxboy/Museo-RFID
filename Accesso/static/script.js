(function () {
  "use strict";

  const SITO_MUSEO_URL = window.SITO_MUSEO_URL;
  const BASE = window.ACCESSO_BASE || "";
  const $ = (id) => document.getElementById(id);

  const tabLogin = $("tab-login");
  const tabReg = $("tab-reg");              // assente se la registrazione e' disattivata
  const tabRecupero = $("tab-recupero");

  const formLogin = $("form-login");
  const formReg = $("form-reg");            // assente se la registrazione e' disattivata
  const formRecupero = $("form-recupero");
  const erroreEl = $("errore");

  function mostraMessaggio(testo, isSuccesso = false) {
    erroreEl.textContent = testo;
    erroreEl.classList.toggle("successo", isSuccesso);
  }

  // Gestisce le 3 modalità: "login", "reg", "recupero"
  function impostaModalita(modo) {
    mostraMessaggio("");
    tabLogin.setAttribute("aria-selected", String(modo === "login"));
    if (tabReg) tabReg.setAttribute("aria-selected", String(modo === "reg"));
    tabRecupero.setAttribute("aria-selected", String(modo === "recupero"));

    formLogin.hidden = modo !== "login";
    if (formReg) formReg.hidden = modo !== "reg";
    formRecupero.hidden = modo !== "recupero";

    const form = { login: formLogin, reg: formReg, recupero: formRecupero }[modo];
    const primo = form && form.querySelector("input, select");
    if (primo) primo.focus();
  }

  tabLogin.addEventListener("click", () => impostaModalita("login"));
  if (tabReg) tabReg.addEventListener("click", () => impostaModalita("reg"));
  tabRecupero.addEventListener("click", () => impostaModalita("recupero"));

  // Accetta solo redirect verso la stessa origin del sito del museo
  function urlDestinazioneSicuro(redirectUrl) {
    const base = new URL(SITO_MUSEO_URL, window.location.href);
    if (!redirectUrl) return base;
    try {
      const candidato = new URL(redirectUrl, base);
      return candidato.origin === base.origin ? candidato : base;
    } catch (e) {
      return base;
    }
  }

  // Invia un form in JSON; restituisce la risposta se va a buon fine, altrimenti null
  async function invia(form, endpoint, payload, messaggioErrore) {
    mostraMessaggio("");
    const bottone = form.querySelector('[type="submit"]');
    if (bottone) bottone.disabled = true;
    try {
      const res = await fetch(BASE + endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      let data = null;
      try { data = await res.json(); } catch (e) { /* risposta non JSON */ }
      if (!res.ok || !data || !data.ok) {
        mostraMessaggio((data && data.errore) || messaggioErrore);
        return null;
      }
      return data;
    } catch (e) {
      mostraMessaggio("Server non raggiungibile. Riprova tra poco.");
      return null;
    } finally {
      if (bottone) bottone.disabled = false;
    }
  }

  function vaiAlSito(data) {
    // redirect_url contiene un token firmato e monouso generato dal server
    window.location.href = urlDestinazioneSicuro(data.redirect_url).toString();
  }

  formLogin.addEventListener("submit", async (e) => {
    e.preventDefault();
    const data = await invia(formLogin, "/api/accedi", {
      username: $("login-user").value.trim(),
      password: $("login-pass").value
    }, "Errore durante l'accesso");
    if (data) vaiAlSito(data);
  });

  if (formReg) {
    formReg.addEventListener("submit", async (e) => {
      e.preventDefault();
      const data = await invia(formReg, "/api/registrati", {
        codice_invito: $("reg-codice").value.trim(),
        username: $("reg-user").value.trim(),
        password: $("reg-pass").value,
        ruolo_lavoro: $("reg-ruolo").value,
        domanda_sicurezza: $("reg-domanda").value,
        risposta_sicurezza: $("reg-risposta").value.trim()
      }, "Errore durante la registrazione");
      if (data) vaiAlSito(data);
    });
  }

  formRecupero.addEventListener("submit", async (e) => {
    e.preventDefault();
    const data = await invia(formRecupero, "/api/recupera", {
      username: $("rec-user").value.trim(),
      domanda_sicurezza: $("rec-domanda").value,
      risposta_sicurezza: $("rec-risposta").value.trim(),
      nuova_password: $("rec-nuova-pass").value
    }, "Impossibile reimpostare la password");
    if (!data) return;

    // Torna al login con lo username già compilato e mostra la conferma in verde
    impostaModalita("login");
    $("login-user").value = data.username || "";
    $("login-pass").value = "";
    $("login-pass").focus();
    mostraMessaggio(data.messaggio || "Password aggiornata!", true);
    formRecupero.reset();
  });
})();
