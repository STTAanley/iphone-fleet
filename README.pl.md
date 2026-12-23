# iPhone Fleet

Zlecasz zadanie AI i patrzysz na żywo, jak wykonuje je na jednym iPhonie albo na dwudziestu, przez kabel USB. Działa z
ChatGPT, Claude, Gemini, każdą usługą zgodną z OpenAI oraz z modelami lokalnymi przez Ollamę lub LM Studio.

[In English](README.md)

![Panel z symulowanymi telefonami](docs/panel.jpg)

- **Sterujesz wieloma naraz.** Zaznacz telefony, a jedno kliknięcie, przesunięcie, klawisz, aplikacja albo lokalizacja
  trafi na wszystkie. Możesz też napisać jedno zadanie: każdy telefon dostanie własne AI, a wyniki zbiorą się na liście.
- **Widzisz wszystko.** Każdy iPhone od 7 do 18 Pro Max narysowany z prawdziwych wymiarów, wszystkie obok siebie, tak duże, jak się da, ze śladem dotyku AI i dziennikiem
  kroków z uzasadnieniem.
- **Ty decydujesz.** Możesz wstrzymać zadanie, zatrzymać jeden telefon albo wszystkie. Klikając w obraz na żywo,
  przejmujesz sterowanie. Domyślnie AI pyta o zgodę przed krokami, które uzna za ryzykowne, np. wysłaniem, zakupem
  lub usunięciem.
- **Loginy.** Zapisujesz je osobno dla każdego telefonu. Wpisuje je program, gdy AI poprosi o nie po nazwie. Na Windowsie
  hasło, które trafi w pole pokazujące tekst, program usuwa, zanim AI spojrzy na ekran.
- **Lokalizacja.** Na zaznaczonych telefonach ustawisz symulowaną pozycję GPS i wrócisz do prawdziwej.
- **Dowolny model.** Różne zadania mogą używać różnych dostawców. Przycisk *Sprawdź* pokazuje, czy model naprawdę widzi
  ekran i trafia w przycisk, bo wiele małych modeli tego nie potrafi.
- **Własne programy.** Zapisuj gotowe zadania albo steruj telefonami ze skryptu: [examples/own_script.py](examples/own_script.py), [pełny opis](docs/api.md).
- **Co widzi ktoś, kto tam stoi?** *Kto wyżej* ustawia telefony w podanych miejscach, szuka w Mapach Apple i
  zapisuje kolejność wyników w arkuszu, ze zrzutami ekranu jako dowodem. Bez AI, ok. 15 sekund na miejsce. Map Google nie
  obsługuje.
- **Także dla Claude Code i innych klientów MCP**, które mogą same obsługiwać telefony.

> **Stan: wczesna wersja.** Potwierdzone na prawdziwym iPhonie 11 z iOS 17.6.1: obraz na żywo, dotyk, pisanie,
> otwieranie aplikacji, symulowana lokalizacja oraz zadania wykonane przez AI w Ustawieniach i Safari. Dwa prawdziwe
> telefony były podłączone i sterowane naraz, 20 tylko jako telefony symulowane. Na iPhonie 8 z iOS 16.7.11 potwierdzono obraz i otwieranie
> aplikacji, a dotyku przez WebDriverAgent jeszcze nie. Automatycznej instalacji sterownika Apple, Ollamy i aplikacji pomocniczej nie
> sprawdzono jeszcze na komputerze, który ich nie ma. **iOS 18 i nowsze nie były jeszcze sprawdzone na prawdziwym
> urządzeniu.**

## Start na Windowsie

1. Pobierz [**iPhone-Fleet.bat**](https://github.com/STTAanley/iphone-fleet/releases/latest/download/iPhone-Fleet.bat) i
   kliknij go dwa razy. Jeśli Windows ostrzeże przed nieznanym plikiem, wybierz *Więcej informacji > Uruchom mimo to*. Za
   pierwszym razem doinstaluje to, czego brakuje, także sterownik USB od Apple. Trwa to kilka minut, potem sekundy.
2. Panel otworzy się w przeglądarce. Kliknij *Dodaj model*. Pierwszy na liście jest darmowy i działa na Twoim komputerze;
   potrzebuje karty graficznej z co najmniej 6 GB pamięci. Możesz też użyć planu Claude albo ChatGPT, który już masz.
3. Podłącz iPhone'a, odblokuj go i stuknij *Zaufaj*. Gdy panel poprosi o tryb dewelopera, pozwól mu go włączyć.
4. W *Ustawienia > Telefony* kliknij *Przygotuj telefony do pracy*. Nie będą zasypiać, a obraz będzie płynniejszy.
5. Napisz, co mają zrobić, na przykład *Otwórz App Store i podaj ocenę aplikacji Glovo*.

Nie masz iPhone'a pod ręką? Otwórz wiersz poleceń w folderze z plikiem i uruchom `iPhone-Fleet.bat --demo 5`, żeby poćwiczyć na
pięciu narysowanych telefonach. Mają Notatki, Ustawienia, Wiadomości i sklep do przećwiczenia logowania. Prawdziwych telefonów program wtedy nie rusza. Do
zadań AI nadal potrzebujesz modelu.

`iPhone-Fleet.bat update` pobiera najnowszą wersję. Program zamkniesz przez *Ustawienia > Zamknij program*. Usuniesz go
poleceniem `uv tool uninstall iphone-fleet`.

**macOS i Linux:** zainstaluj [uv](https://docs.astral.sh/uv/), na Linuksie także `usbmuxd`, a potem uruchom
`uv tool install git+https://github.com/STTAanley/iphone-fleet` i `iphone-fleet`. Tam sprawdzono mniej.

Przydatne opcje: `--demo N`, `--port 9000`, `--no-browser`. Zmienna `IPHONE_FLEET_HOME` przenosi folder z ustawieniami, żeby dwie
kopie programu ich nie dzieliły.

## Który iPhone co potrafi

| iOS | Sposób sterowania | Co trzeba zainstalować na telefonie |
| --- | --- | --- |
| 27 i nowsze | kanał Apple do udostępniania ekranu | nic |
| 17.4 do 26 | usługi deweloperskie Apple | nic |
| 15 i 16 (iPhone 7, 8, X) | WebDriverAgent | [aplikację pomocniczą](docs/webdriveragent.md). Program instaluje ją sam, gdy raz podasz klucz płatnego konta Apple Developer (99 USD rocznie, do 100 telefonów) |

**Obraz się przycina?** Do iOS 26 telefon wysyła zrzuty ekranu, a kolorowy zrzut długo pakuje. Na iPhonie 11 gładka czarna
tapeta podniosła płynność ekranu głównego z 6 do 18 klatek na sekundę. Ustawia ją *Przygotuj telefony do pracy*. Aplikacja
pomocnicza oraz iOS 27 wysyłają wideo.

Na iOS 15 i 16 obraz, otwieranie aplikacji i lokalizacja działają bez aplikacji pomocniczej. Wymagają jej dotyk i pisanie.

Przy wielu telefonach użyj hubów USB z własnym zasilaniem. Jeśli po kilkunastu kolejne się nie pojawiają, podłącz
następny hub do innego kontrolera USB. Każdy telefon zajmuje na komputerze około 100 MB pamięci.

## Dostawcy AI

| Dostawca | Czego potrzebujesz |
| --- | --- |
| Plan ChatGPT | [Codex CLI](https://github.com/openai/codex) po zalogowaniu przez `codex login` |
| Plan Claude | [Claude Code](https://claude.com/claude-code) po zalogowaniu |
| OpenAI, Anthropic, Gemini, OpenRouter | klucz API |
| Ollama | nic, wystarczy jedno kliknięcie. Najlepiej z kartą graficzną 8 GB |
| LM Studio | model, który widzi obrazy |

Naprawdę sprawdzone do tej pory: plan Claude, który na prawdziwym telefonie zrobił każde zlecone zadanie, i Ollama, która nie zrobiła wszystkich. Interfejs zgodny z OpenAI przechodzi też testy z
atrapą serwera. Plan ChatGPT i Anthropic API nie były jeszcze sprawdzone.

Model włączany jednym kliknięciem to [Qwen3.5 4B bez odmów](docs/modele-bez-ograniczen.md), 3,3 GB. **Nie zostawiaj mu telefonu
bez nadzoru.** Z ośmiu krótkich zadań na prawdziwym iPhonie 11 skończył cztery, a raz zmyślił numer telefonu. Plan Claude
zrobił dobrze wszystkie osiem, każde w 7 do 23 sekund. Liczby, których nie było na żadnym ekranie, są w odpowiedzi oznaczone. Jeśli wolisz model, który odmawia
szkodliwych poleceń, wpisz `qwen3.5:4b` w *Ustawienia > Ollama*. Żeby pomóc małym modelom, program sam odczytuje napisy z
każdego zrzutu, ale tylko na Windowsie.

Każdy krok wysyła jeden zrzut ekranu. Przy modelach lokalnych zostaje on na Twoim komputerze, wszyscy pozostali dostawcy
widzą to, co jest na telefonie.

Klucze i hasła są zapisane w `~/.iphone-fleet/config.json`. Na Windowsie są zaszyfrowane dla Twojego konta, na macOS i Linuksie
to zwykły tekst dostępny tylko dla Ciebie. Żeby klucz tam nie trafił, wpisz w jego polu `env:NAZWA`,
a będzie czytany z tej zmiennej środowiskowej. W tym samym folderze jest `history.jsonl` z każdym zakończonym zadaniem,
razem z wpisywanym tekstem.

## Claude Code i inni klienci MCP

Gdy `iphone-fleet` działa:

```
claude mcp add iphone-fleet -- iphone-fleet mcp
```

Przy narzędziu `act` klient sam decyduje, czego dotknąć, więc zgody z panelu go nie dotyczą.

## Bezpieczeństwo

- Panel działa tylko na tym komputerze i odrzuca żądania z innych stron. Nie ma hasła, więc nie wystawiaj go publicznie.
- *Pyta o ryzyko* polega na tym, że model sam oceni, co jest ryzykowne. Gdy to ważne, zwłaszcza przy modelu bez odmów,
  wybierz *Pyta o każdy krok*.
- Tekst na ekranie telefonu może próbować zwieść AI. Ma ono ignorować takie polecenia, ale nie jest to gwarancja.
- Używaj na telefonach, które są Twoje lub którymi możesz zarządzać, i zgodnie z regulaminami aplikacji.

Licencja: [GPL-3.0](LICENSE). Projekt nie jest powiązany z Apple.
