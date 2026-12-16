(function () {
  "use strict";

  const SITO_MUSEO_URL = window.SITO_MUSEO_URL;
  const BASE = window.ACCESSO_BASE || "";

  const tabLogin = document.getElementById("tab-login");
  const tabReg = document.getElementById("tab-reg");
  const tabRecupero = document.getElementById("tab-recupero");
  
  const formLogin = document.getElementById("form-login");
  const formReg = document.getElementById("form-reg");
  const formRecupero = document.getElementById("form-recupero");
  const erroreEl = document.getElementById("errore");

  // Pulisce eventuali vecchi dati all'apertura
  try { sessionStorage.removeItem("museo_utente_corrente"); } catch (e) {}

  function mostraMessaggio(testo, isSuccesso = false) {
    erroreEl.textContent = testo;
    erroreEl.style.color = isSuccesso ? "#16756a" : "#9a4a3a";
  }

  // Gestisce le 3 modalità: "login", "reg", "recupero"
  function impostaModalita(modo) {
    mostraMessaggio("");
    
    tabLogin.setAttribute("aria-selected", String(modo === "login"));
    tabReg.setAttribute("aria-selected", String(modo === "reg"));
    if (tabRecupero) {
      tabRecupero.setAttribute("aria-selected", String(modo === "recupero"));
    }

    formLogin.hidden = modo !== "login";
    formReg.hidden = modo !== "reg";
    if (formRecupero) {
      formRecupero.hidden = modo !== "recupero";
    }
  }

  tabLogin.addEventListener("click", () => impostaModalita("login"));
  tabReg.addEventListener("click", () => impostaModalita("reg"));
  if (tabRecupero) {
    tabRecupero.addEventListener("click", () => impostaModalita("recupero"));
  }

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

  function vaiAlSito(data) {
    // redirect_url contiene un token firmato dal server: nome e ruolo non
    // vengono più passati in chiaro nell'URL.
    const url = urlDestinazioneSicuro(data.redirect_url);
    window.location.href = url.toString();
  }

  async function inviaForm(form, endpoint, payload, messaggioErrore) {
    mostraMessaggio("");
    const bottone = form.querySelector('[type="submit"]');
    if (bottone) bottone.disabled = true;

    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });

      let data = null;
      try { data = await res.json(); } catch (e) { /* risposta non JSON */ }

      if (!res.ok || !data || !data.utente) {
        mostraMessaggio((data && data.errore) || messaggioErrore);
        return;
      }
      vaiAlSito(data);
    } catch (e) {
      mostraMessaggio("Server non raggiungibile. Riprova tra poco.");
    } finally {
      if (bottone) bottone.disabled = false;
    }
  }

  formLogin.addEventListener("submit", (e) => {
    e.preventDefault();
    inviaForm(formLogin, BASE + "/api/accedi", {
      username: document.getElementById("login-user").value.trim(),
      password: document.getElementById("login-pass").value
    }, "Errore durante l'accesso");
  });

  formReg.addEventListener("submit", (e) => {
    e.preventDefault();
    inviaForm(formReg, BASE + "/api/registrati", {
      username: document.getElementById("reg-user").value.trim(),
      password: document.getElementById("reg-pass").value,
      ruolo_lavoro: document.getElementById("reg-ruolo").value,
      domanda_sicurezza: document.getElementById("reg-domanda").value,
      risposta_sicurezza: document.getElementById("reg-risposta").value.trim()
    }, "Errore durante la registrazione");
  });

  // Gestione invio form Recupero Password / Username
  if (formRecupero) {
    formRecupero.addEventListener("submit", async (e) => {
      e.preventDefault();
      mostraMessaggio("");
      const bottone = formRecupero.querySelector('[type="submit"]');
      if (bottone) bottone.disabled = true;

      try {
        const res = await fetch(BASE + "/api/recupera", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ruolo_lavoro: document.getElementById("rec-ruolo").value,
            domanda_sicurezza: document.getElementById("rec-domanda").value,
            risposta_sicurezza: document.getElementById("rec-risposta").value.trim(),
            nuova_password: document.getElementById("rec-nuova-pass").value
          })
        });

        let data = null;
        try { data = await res.json(); } catch (e) {}

        if (!res.ok || !data || !data.ok) {
          mostraMessaggio((data && data.errore) || "Impossibile recuperare l'account");
          return;
        }

        // Torna al login, compila in automatico lo username recuperato e mostra la conferma in verde
        impostaModalita("login");
        document.getElementById("login-user").value = data.username || "";
        document.getElementById("login-pass").value = "";
        mostraMessaggio(data.messaggio || "Password aggiornata!", true);
        formRecupero.reset();
      } catch (e) {
        mostraMessaggio("Server non raggiungibile. Riprova tra poco.");
      } finally {
        if (bottone) bottone.disabled = false;
      }
    });
  }
})();