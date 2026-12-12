#pragma once

// Setup-Seite (Captive Portal) – eingebettet im Flash
static const char PORTAL_HTML[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>Buzzer einrichten</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;
background:#f0f0f0;min-height:100vh;display:flex;align-items:center;
justify-content:center;padding:20px}
.card{background:#fff;border-radius:20px;padding:32px 24px;
max-width:380px;width:100%;box-shadow:0 8px 32px rgba(0,0,0,.12)}
.icon{width:72px;height:72px;background:linear-gradient(135deg,#667eea,#764ba2);
border-radius:50%;margin:0 auto 16px;display:flex;align-items:center;
justify-content:center;font-size:32px}
h1{font-size:22px;color:#111;text-align:center;margin-bottom:4px}
.sub{color:#888;font-size:14px;text-align:center;margin-bottom:28px}
label{display:block;font-size:13px;font-weight:600;color:#444;margin-bottom:6px}
select,input{width:100%;padding:12px 14px;border:2px solid #e8e8e8;
border-radius:12px;font-size:16px;outline:none;margin-bottom:16px;
background:#fff;-webkit-appearance:none;appearance:none;
transition:border-color .2s}
select:focus,input:focus{border-color:#667eea}
button{width:100%;padding:14px;background:linear-gradient(135deg,#667eea,#764ba2);
color:#fff;border:none;border-radius:12px;font-size:17px;font-weight:600;
cursor:pointer;margin-top:4px;letter-spacing:.3px}
button:active{opacity:.9}
.hint{font-size:12px;color:#aaa;text-align:center;margin-top:16px}
</style>
</head>
<body>
<div class="card">
  <div class="icon">🎯</div>
  <h1>Buzzer %NR% einrichten</h1>
  <p class="sub">Verbinde den Buzzer mit deinem WLAN</p>
  <form action="/save" method="POST">
    <label>WLAN-Netzwerk</label>
    <select name="ssid" id="sel">
      <option>⏳ Netzwerke werden geladen…</option>
    </select>
    <label>Passwort</label>
    <input type="password" name="password" placeholder="WLAN-Passwort"
           autocomplete="off" autocorrect="off" spellcheck="false">
    <button type="submit">Verbinden ›</button>
  </form>
  <p class="hint">Nach dem Speichern startet der Buzzer neu.</p>
</div>
<script>
fetch('/scan').then(r=>r.json()).then(nets=>{
  var s=document.getElementById('sel');
  s.innerHTML='<option value="">– Netzwerk wählen –</option>';
  nets.forEach(function(n){
    var o=document.createElement('option');
    o.value=n.ssid; o.textContent=n.ssid+' ('+n.rssi+' dBm)';
    s.appendChild(o);
  });
}).catch(function(){
  document.getElementById('sel').innerHTML=
    '<option value="">– Scan fehlgeschlagen –</option>';
});
</script>
</body>
</html>
)rawliteral";

static const char PORTAL_SAVING[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Verbinde…</title>
<style>
body{font-family:-apple-system,sans-serif;display:flex;align-items:center;
justify-content:center;min-height:100vh;background:#f0f0f0}
.card{background:#fff;border-radius:20px;padding:48px 32px;text-align:center;
box-shadow:0 8px 32px rgba(0,0,0,.12);max-width:360px;width:100%}
.spinner{width:48px;height:48px;border:5px solid #e8e8e8;
border-top-color:#667eea;border-radius:50%;
animation:spin .8s linear infinite;margin:0 auto 24px}
@keyframes spin{to{transform:rotate(360deg)}}
h2{color:#111;margin-bottom:8px;font-size:20px}
p{color:#888;line-height:1.5}
</style>
</head>
<body>
<div class="card">
  <div class="spinner"></div>
  <h2>Verbinde mit WLAN…</h2>
  <p>Der Buzzer startet neu.<br>Diese Seite kann geschlossen werden.</p>
</div>
</body>
</html>
)rawliteral";
