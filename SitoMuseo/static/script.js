(function(){
  "use strict";
  var $ = function(s){ return document.querySelector(s); };
  var NOMI = ["Lun","Mar","Mer","Gio","Ven","Sab","Dom"];
  var SALE = ["Sala A","Sala B","Sala C"];
  var PUO = !!window.PUO_SENSORI;           /* il server controlla comunque il ruolo */
  var st = {dati:null, sala:null, q:"", maxId:null, cfg:null, timer:null, rimasti:0, ogni:5, inCorso:false, ultima:null};

  function esc(s){ return String(s).replace(/[&<>"']/g, function(c){
    return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]; }); }
  function pref(k, v){ try{ if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); }catch(e){} return null; }
  function toast(t){
    var d = document.createElement("div"); d.className = "toast"; d.textContent = t;
    $("#toasts").appendChild(d); setTimeout(function(){ d.remove(); }, 3500);
  }
  function fa(ts){
    var s = Math.max(0, Math.round((Date.now() - new Date(ts).getTime()) / 1000));
    if (s < 60) return s + " s fa";
    if (s < 3600) return Math.floor(s/60) + " min fa";
    return Math.floor(s/3600) + " h fa";
  }
  function classeSala(n){ return n === "Sala B" ? "b" : n === "Sala C" ? "c" : ""; }
  function breve(epc){ return epc.slice(-6).toUpperCase(); }

  function chiama(metodo, url, corpo){
    return fetch(url, {method:metodo, cache:"no-store", credentials:"same-origin",
      headers:{"Content-Type":"application/json"}, body: corpo ? JSON.stringify(corpo) : undefined
    }).then(function(r){
      if (r.status === 401){                    /* sessione scaduta: torna all'accesso */
        window.location.href = window.ACCESSO_URL;
        throw new Error("Sessione scaduta");
      }
      return r.json().then(function(j){ if (!r.ok) throw new Error(j.errore || "Errore del server"); return j; });
    });
  }

  /* ---------- tema ---------- */
  function setTema(t){
    document.documentElement.setAttribute("data-tema", t);
    $("#tema").textContent = t === "scuro" ? "Tema chiaro" : "Tema scuro";
    pref("museo-tema", t);
  }
  setTema(pref("museo-tema") || (matchMedia("(prefers-color-scheme: dark)").matches ? "scuro" : "chiaro"));
  $("#tema").addEventListener("click", function(){
    setTema(document.documentElement.getAttribute("data-tema") === "scuro" ? "chiaro" : "scuro");
  });

  /* ---------- numeri animati ---------- */
  function conta(el, a){
    var da = Number(el.dataset.v || 0); el.dataset.v = a;
    if (da === a || matchMedia("(prefers-reduced-motion: reduce)").matches){ el.textContent = a.toLocaleString("it-IT"); return; }
    var t0 = performance.now();
    (function passo(t){
      var p = Math.min(1, (t - t0) / 700), e = 1 - Math.pow(1 - p, 3);
      el.textContent = Math.round(da + (a - da) * e).toLocaleString("it-IT");
      if (p < 1) requestAnimationFrame(passo);
    })(t0);
  }

  /* ---------- grafico ---------- */
  function disegnaSerie(s){
    var max = Math.max.apply(null, s.concat([1])), w = 300, h = 64, dx = w / (s.length - 1);
    var pts = s.map(function(v, i){ return [i * dx, h - 4 - (v / max) * (h - 10)]; });
    var linea = pts.map(function(p, i){ return (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1); }).join(" ");
    $("#spark").innerHTML =
      '<path d="' + linea + ' L' + w + ' ' + h + ' L0 ' + h + 'Z" fill="var(--ok)" opacity=".14"/>' +
      '<path d="' + linea + '" fill="none" stroke="var(--ok)" stroke-width="2" vector-effect="non-scaling-stroke"/>';
  }

  /* ---------- planimetria ---------- */
  function disegnaPianta(d){
    $("#pianta").innerHTML = SALE.map(function(nome){
      var s = d.sale[nome] || {presenti:0, epc:[]};
      var punti = s.epc.slice(0, 14).map(function(p){
        var fresco = Date.now() - new Date(p.ts).getTime() < 15000;
        return '<span class="punto' + (fresco ? " fresco" : "") + '" title="' + esc(p.epc) + '">' + esc(breve(p.epc)) + "</span>";
      }).join("");
      var piu = s.epc.length > 14 ? '<span class="vuota">+' + (s.epc.length - 14) + "</span>" : "";
      var offline = s.lettore_online === false ? '<small class="offline">Lettore non raggiungibile</small>' : "";
      return '<button type="button" class="sala" data-sala="' + nome + '" aria-pressed="' + (st.sala === nome) + '">' +
        "<h3>" + nome + '<span class="n">' + s.presenti + "</span></h3><small>" + (s.presenti === 1 ? "biglietto rilevato" : "biglietti rilevati") + "</small>" + offline +
        '<div class="punti">' + (punti + piu || '<span class="vuota">Nessuno rilevato</span>') + "</div></button>";
    }).join("");
  }
  $("#pianta").addEventListener("click", function(ev){
    var b = ev.target.closest(".sala"); if (!b) return;
    st.sala = st.sala === b.dataset.sala ? null : b.dataset.sala;
    $("#filtro-info").textContent = st.sala ? "Filtro attivo: " + st.sala + " (tocca di nuovo per toglierlo)" : "Tocca una sala per filtrare le tabelle";
    if (st.dati) mostra(st.dati, true);
  });
  $("#cerca").addEventListener("input", function(){ st.q = this.value.trim().toLowerCase(); if (st.dati) mostra(st.dati, true); });

  /* ---------- tabelle ---------- */
  function passa(r){
    if (st.sala && r.sala !== st.sala) return false;
    return !st.q || (r.epc + " " + r.sala).toLowerCase().indexOf(st.q) !== -1;
  }
  function mostra(d, soloFiltro){
    st.dati = d;
    var nuovi = 0;
    if (!soloFiltro){
      var top = d.eventi.length ? d.eventi[0].id : 0;
      if (st.maxId !== null) nuovi = d.eventi.filter(function(e){ return e.id > st.maxId; }).length;
      var prec = st.maxId; st.maxId = top;
      d.eventi.forEach(function(e){ e._nuovo = prec !== null && e.id > prec; });
      if (nuovi) toast(nuovi === 1 ? "Nuovo evento ricevuto" : nuovi + " nuovi eventi ricevuti");
      var presenti = SALE.reduce(function(n, s){ return n + (d.sale[s] ? d.sale[s].presenti : 0); }, 0);
      conta($("#k-presenti"), presenti); conta($("#k-biglietti"), d.visti_oggi);
      conta($("#k-oggi"), d.oggi); conta($("#k-totale"), d.totale);
      disegnaSerie(d.serie); disegnaPianta(d);
    }
    var v = d.visitatori.filter(passa);
    $("#corpo-visitatori").innerHTML = v.length ? v.map(function(r){
      return '<tr><td class="epc">' + esc(r.epc) + '</td><td><span class="tag ' + classeSala(r.sala) + '"></span>' + esc(r.sala) +
        '</td><td><span class="pill' + (r.presente ? "" : " fuori") + '">' + (r.presente ? "Rilevato ora" : "Non rilevato") +
        '</span></td><td title="' + esc(r.ora) + '" data-ts="' + esc(r.visto_utc) + '">' + fa(r.visto_utc) + "</td></tr>";
    }).join("") : '<tr><td colspan="4" class="vuoto">' + (d.visitatori.length ? "Nessun risultato con questo filtro" : "Nessun biglietto visto oggi. Appena un lettore invia dati compariranno qui.") + "</td></tr>";
    var e = d.eventi.filter(passa);
    $("#corpo-eventi").innerHTML = e.length ? e.map(function(r){
      return '<tr class="' + (r._nuovo ? "nuovo" : "") + '"><td>' + esc(r.ora) + '</td><td class="epc">' + esc(r.epc) +
        '</td><td><span class="tag ' + classeSala(r.sala) + '"></span>' + esc(r.sala) + "</td><td>" +
        (r.evento === "ENTRATA_NEL_RAGGIO" ? "Entrata nel raggio" : "Uscita dal raggio") + "</td><td>" + esc(r.rssi) + " dBm</td></tr>";
    }).join("") : '<tr><td colspan="5" class="vuoto">Nessun evento da mostrare</td></tr>';
  }

  /* ---------- sensori ---------- */
  function msg(t, err){ var m = $("#msg"); m.textContent = t || ""; m.className = err ? "errore" : ""; }
  function giorniTesto(g){ return g.length === 7 ? "tutti i giorni" : g.length ? g.map(function(i){ return NOMI[i]; }).join(", ") : "nessun giorno"; }

  $("#giorni").innerHTML = NOMI.map(function(n, i){
    return '<label><input type="checkbox" value="' + i + '" checked><span>' + n + "</span></label>"; }).join("");

  function mostraSensori(c){
    st.cfg = c;
    var on = !!c.attivo, man = c.modo === "manuale";
    $("#pannello-sensori").setAttribute("data-stato", on ? "acceso" : "spento");
    $("#stato-titolo").textContent = on ? "Sensori accesi" : "Sensori spenti";
    $("#stato-sotto").textContent = man ? "Controllo manuale: nessun orario automatico."
      : "Programma: " + c.da + "–" + c.a + ", " + giorniTesto(c.giorni) + ".";
    var sw = $("#interruttore");
    sw.disabled = !man || !PUO; sw.setAttribute("aria-checked", String(on));
    sw.title = !PUO ? "Il tuo ruolo non può modificare i sensori."
      : man ? "" : "In modalità programmata i sensori seguono l’orario. Passa a Manuale per usare l’interruttore.";
    document.querySelectorAll(".modo button").forEach(function(b){
      b.setAttribute("aria-pressed", String(b.dataset.modo === c.modo)); b.disabled = !PUO;
    });
    $("#programma").querySelectorAll("input, button").forEach(function(el){ el.disabled = !PUO; });
    $("#programma").hidden = man;
    if (!$("#programma").contains(document.activeElement)){
      $("#da").value = c.da; $("#a").value = c.a;
      document.querySelectorAll("#giorni input").forEach(function(i){ i.checked = c.giorni.indexOf(Number(i.value)) !== -1; });
    }
  }
  function caricaSensori(){
    return chiama("GET", "/api/sensori").then(mostraSensori).catch(function(){
      $("#stato-titolo").textContent = "Controllo sensori non disponibile";
      $("#stato-sotto").textContent = "Il server non risponde all’indirizzo /api/sensori.";
    });
  }
  function salva(parz, ok){
    msg("Salvataggio in corso…");
    return chiama("POST", "/api/sensori", parz).then(function(c){ mostraSensori(c); msg(ok || "Salvato."); })
      .catch(function(e){ msg(e.message, true); });
  }
  $("#interruttore").addEventListener("click", function(){
    if (!st.cfg) return;
    var acc = !st.cfg.attivo;
    salva({modo:"manuale", acceso:acc}, acc ? "Sensori accesi." : "Sensori spenti.");
  });
  document.querySelectorAll(".modo button").forEach(function(b){
    b.addEventListener("click", function(){
      if (st.cfg && st.cfg.modo === b.dataset.modo) return;
      salva({modo:b.dataset.modo}, b.dataset.modo === "manuale" ? "Passato al controllo manuale." : "Programma attivato.");
    });
  });
  $("#programma").addEventListener("submit", function(ev){
    ev.preventDefault();
    var g = Array.prototype.map.call(document.querySelectorAll("#giorni input:checked"), function(i){ return Number(i.value); });
    if (!g.length){ msg("Scegli almeno un giorno.", true); return; }
    salva({modo:"programmato", da:$("#da").value, a:$("#a").value, giorni:g}, "Programma salvato.");
  });

  /* ---------- aggiornamento ---------- */
  function info(extra){
    $("#agg-info").innerHTML = "Ultimo aggiornamento: <strong>" + (st.ultima || "—") + "</strong>" + (extra ? "<br>" + extra : "");
  }
  function aggiorna(){                         /* risolve a true se i dati sono arrivati */
    if (st.inCorso) return Promise.resolve(null);   /* gia' in corso */
    st.inCorso = true;
    return chiama("GET", "/api/dati").then(function(d){
      mostra(d); st.ultima = new Date().toLocaleTimeString("it-IT");
      return caricaSensori().then(function(){ return true; });
    }).catch(function(){ info("Aggiornamento non riuscito. Riprovo al prossimo turno."); return false; })
    .then(function(ok){ st.inCorso = false; st.rimasti = st.ogni; if (ok) conto(); return ok; });
  }
  function conto(){ if (st.ogni > 0 && !st.inCorso) info("Prossimo aggiornamento tra " + st.rimasti + " s"); }
  function avvia(){
    clearInterval(st.timer); st.rimasti = st.ogni;
    if (!st.ogni){ info("Aggiornamento automatico disattivato."); return; }
    conto();
    st.timer = setInterval(function(){
      if (document.hidden) return;              /* tab in background: risparmia richieste */
      st.rimasti -= 1;
      if (st.rimasti <= 0) aggiorna(); else conto();
    }, 1000);
  }
  document.addEventListener("visibilitychange", function(){ if (!document.hidden && st.ogni) aggiorna(); });
  $("#intervallo").addEventListener("change", function(){ st.ogni = Number(this.value); pref("museo-intervallo", this.value); avvia(); });
  $("#aggiorna-ora").addEventListener("click", function(){ aggiorna().then(avvia); });
  document.addEventListener("keydown", function(ev){
    if ((ev.key === "r" || ev.key === "R") && !ev.metaKey && !ev.ctrlKey && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)){
      aggiorna().then(function(ok){ avvia(); if (ok !== null) toast(ok ? "Dati aggiornati" : "Aggiornamento non riuscito"); });
    }
  });

  /* tiene vivi i "x s fa" della tabella senza chiamare il server */
  setInterval(function(){
    if (document.hidden) return;
    document.querySelectorAll("#corpo-visitatori [data-ts]").forEach(function(td){ td.textContent = fa(td.dataset.ts); });
  }, 1000);

  var p = pref("museo-intervallo");
  if (p !== null && document.querySelector('#intervallo option[value="' + p + '"]')) st.ogni = Number(p);
  $("#intervallo").value = String(st.ogni);
  aggiorna().then(avvia);
})();
