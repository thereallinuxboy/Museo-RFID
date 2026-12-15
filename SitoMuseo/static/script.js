(function () {
      const ACCESSO_URL = {{ accesso_url | tojson }};
      const params = new URLSearchParams(window.location.search);
      const utente = (params.get("utente") || {{ utente | tojson }} || "").trim();
      const ruolo = (params.get("ruolo") || {{ ruolo | tojson }} || "").trim();

      // Se si apre direttamente il sito senza passare dall'accesso, rimanda alla pagina di accesso
      if (!utente || !ruolo) {
        window.location.href = ACCESSO_URL + "/";
        return;
      }

      // Pulisce i parametri dall'URL così al refresh viene richiesta di nuovo l'autenticazione
      if (window.location.search) {
        window.history.replaceState({}, document.title, window.location.pathname);
      }

      document.getElementById("saluto-utente").textContent = "Operatore connesso: " + utente;
      const badge = document.getElementById("badge-ruolo");
      badge.textContent = "Ruolo: " + ruolo;
      badge.hidden = false;

      async function caricaDati() {
        try {
          const res = await fetch("/api/dati", { cache: "no-store" });
          if (!res.ok) return;
          const d = await res.json();
          const presenti = Object.values(d.sale || {}).reduce((acc, s) => acc + (s.presenti || 0), 0);
          document.getElementById("k-presenti").textContent = presenti;
          document.getElementById("k-biglietti").textContent = (d.visitatori || []).length;
          document.getElementById("k-oggi").textContent = d.oggi || 0;
          document.getElementById("k-totale").textContent = d.totale || 0;

          const tbody = document.getElementById("corpo-eventi");
          tbody.innerHTML = (d.eventi || []).slice(0, 30).map((ev) =>
            "<tr><td>" + ev.ora + "</td><td>" + ev.sala + "</td><td>" + ev.evento +
            "</td><td><code>" + ev.epc + "</code></td><td>" + ev.rssi + " dBm</td></tr>"
          ).join("") || "<tr><td colspan='5'>Nessun evento ancora registrato</td></tr>";
        } catch (e) {}
      }

      caricaDati();
      setInterval(caricaDati, 5000);
    })();