# Lumen Notes auf Desktop

Lumen Notes verwendet dieselbe laufende Server-Oberfläche und denselben
Datenbestand wie Lumen Server. `tools_app.py` → `server_notes_app.py` →
`server_app_window.py` öffnet sie mit der bestehenden Geräteanbindung.
Berechtigungen und Widerruf gelten weiterhin; ohne Anbindung gibt es keinen
zweiten lokalen Benutzer-Notizeditor und keinen separaten Notes-Abgleich.

Die früher kopierten Serverkomponenten, der Offline-WebChannel-Editor und dessen
Buildskript sind entfernt. Für die Oberfläche wird ausschließlich der Server
entwickelt und bereitgestellt. Der lokale Gedächtniseditor bleibt unabhängig
davon erhalten. Einzelheiten: [Desktop-Verantwortlichkeiten](desktop-retirement.md).

Der gemeinsame Host erneuert seine auf 15 Minuten begrenzte App-Sitzung eine
Minute vor Ablauf über die bestehende native Geräteverbindung. Auch eine nur
zeitlich abgelaufene Sitzung lässt sich im selben Fenster erneut prüfen;
Editor, Cookie und CSRF bleiben erhalten. Die Erneuerung enthält keine
Inhaltsänderung und wiederholt keine Schreibaufträge. Server, Konto, Gerät,
App und aktuelle Freigaben werden erneut geprüft. Abmeldung, Sitzungsrotation
und Widerruf können nicht dadurch rückgängig gemacht werden. Ein unbekannter
Ausgang eines Schreibauftrags, den das Programm selbst sendet, bleibt gesperrt.
Was die Seite selbst schreibt, sperrt nichts: Das Fenster sendet nie etwas erneut,
und die Seite verhält sich wie im Browser.

Die Fensteruhr zählt den Standby mit; nach dem Aufwachen wird deshalb vor der
ersten Anfrage erneuert. Ein einzelner Aussetzer sperrt nichts: Erst der dritte
fehlgeschlagene Sitzungsabruf in Folge sperrt das Fenster. Es versucht es dann
alle fünf Sekunden selbst, solange die Sitzung erneuerbar ist, und kommt ohne
Klick zurück; die Seite wird dabei nur eingefroren. Audio Studio, Vault und eine
laufende Besprechung werden beim Sperren verworfen und danach neu geladen.
Abgelehnter Zugang, ein anderes Konto, ein getrenntes Gerät, Cookie-,
Zertifikats- und Rendererfehler sperren wie bisher ohne eigene Versuche. Nach
einem Versionswechsel lädt das Fenster die Seite nicht von sich aus neu, wie ein
offener Browser-Tab; „Neu laden“ der Seite selbst bringt die neue Version.

Das gilt ebenso für Projekte, Code, Audio Studio, Vault, Inbox und Photos. Der allgemeine
Compose-Starter bleibt lokal; der isolierte Compose-Text-Pilot ist kein normaler
Server-App-Einstieg.
