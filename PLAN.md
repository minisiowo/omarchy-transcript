# Omarchy Transcript

Plan przed implementacją. Osobny projekt publiczny, roboczy identyfikator
`io.github.minisiowo.transcript`. Dotychczasowy linux-yt-transcript-copier
pozostaje niezależny. Pierwszym źródłem jest YouTube.

## Jak użytkownik korzysta z wtyczki

1. **Quick Copy**. Użytkownik kopiuje URL i naciska skrót albo wybiera
   „Transcript — Quick Copy” w launcherze. Wtyczka odczytuje schowek raz,
   pokazuje na pasku stan pobierania i po sukcesie kopiuje Markdown.
   Powiadomienie potwierdza wynik. Nie trzeba otwierać panelu.
2. **Panel**. Drugi skrót albo prawy przycisk na ikonie na pasku otwiera panel
   na aktywnym monitorze. Użytkownik może wkleić inny adres, sprawdzić
   dostępne ścieżki, wybrać język i uruchomić pobieranie. Enter zatwierdza,
   Esc zamyka panel bez anulowania pracy. Akcja anulowania jest jawna.
3. **Pasek**. Ikona zawsze widoczna. Lewy przycisk uruchamia Quick Copy,
   prawy otwiera panel. Podczas pracy kliknięcie pokazuje szczegóły.
4. **Historia**. Panel pokazuje tytuł, kanał, język i datę. Można skopiować
   wynik ponownie bez sieci, zapisać go jako plik .md, usunąć wpis lub
   wyczyścić historię. Konfigurowalny limit to domyślnie 20 wyników lokalnie, z możliwością
   wyłączenia zapisu. Dane prywatne w XDG_DATA_HOME poza katalogiem pluginu.
   Eksport wymaga wyboru ścieżki i potwierdzenia nadpisania.

## Reguły wyniku

- Proponowana kolejność dla Quick Copy to język oryginalny, angielski, polski.
  Kolejność konfigurowalna. W obrębie języka preferuj napisy autora,
  następnie automatyczne w tym języku. Rozróżniaj warianty regionalne.
- Osobno oznaczaj tłumaczenia YouTube. Użytkownik może wybrać je ręcznie
  lub włączyć jako ostatnią opcję Quick Copy. Domyślnie wyłączone.
  Przy nieznanym języku nie oznaczaj ścieżki jako pewnego oryginału.
- Zachowaj segmenty z czasami wewnętrznie. Domyślny Markdown zawiera
  nagłówek z tytułem, kanał, kanoniczny URL, język, czas trwania, typ napisów i tekst
  bez czasów. Nie dodawaj poleceń dla AI do zwykłego kopiowania.
- Pusty wynik, błąd lub anulowanie pozostawiają schowek bez zmian.
  Jeśli w trakcie użytkownik skopiował coś innego, udostępnij wynik
  do ręcznego skopiowania w panelu. Ponowne wywołanie podczas pracy
  pokazuje aktywne zadanie zamiast uruchamiać drugie.

## Etapy i kryteria odbioru

### 1. Sprawdzenie integracji i Quick Copy

Gemini Neon medium sprawdza na zainstalowanym Omarchy działanie IPC
przy aktywnym widżecie, panel na aktywnym ekranie oraz sposób rejestracji
launchera i skrótów. Ustala, co wymaga osobnego kroku po instalacji z Git.
Sprawdza dostępność systemowego modułu yt_dlp i obsługę ścieżek przez CLI
przed wyborem wariantu. Preferowany osobny proces Python z systemowym
yt-dlp, bez venv, oraz wl-paste i wl-copy. QML odpowiada za interfejs
i stan jednej usługi. Proces pobierający przekazuje ustrukturyzowany wynik.
Nie przekazuj transkrypcji w argumentach procesu.

Odbiór obejmuje testy offline dla watch, youtu.be, shorts, live, embed,
błędnych domen, wyboru języka, braku napisów, pustych danych i Markdown.
Sprawdź też prawdziwy publiczny film oraz obsługę limitu czasu, błędu
logowania i braku zależności. Zachowaj opcjonalną obsługę pliku cookies
poza repozytorium. Nie pobieraj danych logowania automatycznie.

### 2. Panel, historia i eksport

Gemini Neon medium buduje panel QML z obsługą klawiatury, motywu oraz
tłumaczeń EN i PL. Brak monitorowania schowka w tle. Ogranicz rozmiary
odpowiedzi i czas pracy. Dane z sieci wyświetlaj jako zwykły tekst.
Testuj złośliwe znaczniki w tytule, niedozwolone nazwy plików, przerwany
zapis, wyłączenie historii, ponowne kopiowanie i zmianę schowka.

### 3. Wydanie publiczne 1.0

Codex ocenia zmiany po każdym etapie, odtwarza testy i kieruje poprawki
do Gemini Neon medium. Przed wydaniem sprawdza walidację manifestu,
renderowanie stanów przez omarchy agent look plugin, obsługę na wielu
monitorach, instalację, aktualizację i usunięcie. README po angielsku
opisuje zależności, skróty, historię, prywatność i diagnostykę.
Publikacja repozytorium to oddzielny krok.

### 4. Wersja 1.1 — podsumowania i rozmowa

Pierwsza akcja „Podsumuj” ma dać krótkie streszczenie po polsku, główne
wnioski i możliwość zadania kolejnego pytania o ten sam film. Sprawdź
integrację z agentem wybranym w Omarchy, obsługę długiego tekstu i to,
czy można ograniczyć dostęp modelu do narzędzi. Transkrypcja jest materiałem
źródłowym i może zawierać obce instrukcje. Nie uruchamiaj na jej podstawie
komend. Przed wysłaniem pokaż miejsce docelowe i wymagaj świadomego wyboru
akcji. Quick Copy działa bez modelu. Alternatywą jest skopiowanie gotowego
polecenia z materiałem do samodzielnego wklejenia w dowolnym czacie.
