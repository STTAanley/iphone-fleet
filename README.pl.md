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
- **Loginy.** Zapisujesz je osobno dla każdego telefonu. Wpisuje je program, gdy AI poprosi o nie po nazwie, więc AI nigdy
  nie widzi hasła.
- **Lokalizacja.** Na zaznaczonych telefonach ustawisz symulowaną pozycję GPS i wrócisz do prawdziwej.
- **Dowolny model.** Różne zadania mogą używać różnych dostawców. Przycisk *Sprawdź* pokazuje, czy model naprawdę widzi
  ekran i trafia w przycisk, bo wiele małych modeli tego nie potrafi.
- **Własne programy.** Zapisuj gotowe zadania albo steruj telefonami ze skryptu: [examples/own_script.py](examples/own_script.py).
- **Także dla Claude Code i innych klientów MCP**, które mogą same obsługiwać telefony.

> **Stan: wczesna wersja.** Potwierdzone na prawdziwym iPhonie 11 z iOS 17.6.1: obraz na żywo, dotyk, pisanie,
> otwieranie aplikacji, symulowana lokalizacja oraz zadania wykonane przez AI w Ustawieniach i Safari. Dwa prawdziwe
> telefony były podłączone i sterowane naraz, 20 tylko jako telefony symulowane. Na iPhonie 8 z iOS 16.7.11 potwierdzono obraz i otwieranie
> aplikacji, a dotyku przez WebDriverAgent jeszcze nie. **iOS 18 i nowsze nie były jeszcze sprawdzone na prawdziwym
> urządzeniu.**

## Start

Potrzebujesz [uv](https://docs.astral.sh/uv/). Na Windowsie także iTunes **ze strony
[apple.com](https://www.apple.com/itunes/download/win64)**, a nie ze sklepu Microsoft, bo zawiera sterownik USB. Na Linuksie
potrzebny jest `usbmuxd`.

```
uv tool install git+https://github.com/STTAanley/iphone-fleet
iphone-fleet
```

Panel otworzy się pod adresem http://127.0.0.1:8787, a wszystko wyjaśnia w nim zakładka *Instrukcja*. Mając kopię
repozytorium na Windowsie, wystarczy kliknąć dwa razy `start-windows.bat`. Żeby go obejrzeć bez telefonu, uruchom `iphone-fleet --demo 20`.

1. Podłącz iPhone'a, odblokuj go i stuknij *Zaufaj*.
2. Gdy panel poprosi o tryb dewelopera, kliknij telefon i pozwól panelowi go włączyć albo zezwól na to raz dla wszystkich
   w Ustawieniach. Na telefonie z kodem blokady trzeba
   to zrobić ręcznie: Ustawienia > Prywatność i ochrona > Tryb dewelopera.
3. Ustaw autoblokadę na *Nigdy*, bo zablokowanego telefonu nie da się obsługiwać.
4. Dodaj dostawcę AI, zaznacz telefony i wpisz zadanie.

| iOS | Sposób sterowania | Co trzeba zainstalować na telefonie |
| --- | --- | --- |
| 27 i nowsze | kanał Apple do udostępniania ekranu | nic |
| 17.4 do 26 | usługi deweloperskie Apple | nic |
| 15 i 16 | WebDriverAgent | [aplikację pomocniczą, jednorazowo](docs/webdriveragent.md) |

Na iOS 17.4 do 26 obraz telefonu, którego dotykasz, ma ok. 9 klatek na sekundę, a gdy naraz porusza się wiele, mniej, bo
jeden kontroler USB 2 przenosi tylko ok. 35 MB/s. iOS 27 przesyła wideo.

Na iOS 15 i 16 obraz, otwieranie aplikacji i lokalizacja działają bez aplikacji pomocniczej. Wymagają jej dotyk i pisanie.

Przy wielu telefonach użyj hubów USB z własnym zasilaniem. Jeśli po kilkunastu kolejne się nie pojawiają, podłącz
następny hub do innego kontrolera USB. Każdy telefon zajmuje na komputerze około 100 MB pamięci.

## Dostawcy AI

| Dostawca | Czego potrzebujesz |
| --- | --- |
| Plan ChatGPT | [Codex CLI](https://github.com/openai/codex) po zalogowaniu przez `codex login` |
| Plan Claude | [Claude Code](https://claude.com/claude-code) po zalogowaniu |
| OpenAI, Anthropic, Gemini, OpenRouter | klucz API |
| Ollama, LM Studio | model, który widzi obrazy |

Naprawdę sprawdzone do tej pory: plan Claude i połączenie z Ollamą. Interfejs zgodny z OpenAI przechodzi też testy z
atrapą serwera. Plan ChatGPT i Anthropic API nie były jeszcze sprawdzone.
Wybór modelu lokalnego na kartę 8 GB opisują [modele bez ograniczeń](docs/modele-bez-ograniczen.md).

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
- Opcja *Pytaj mnie przed ryzykownym krokiem* polega na tym, że model sam oceni, co jest ryzykowne. Gdy to ważne, wybierz
  *przed każdym krokiem*.
- Tekst na ekranie telefonu może próbować zwieść AI. Ma ono ignorować takie polecenia, ale nie jest to gwarancja.
- Używaj na telefonach, które są Twoje lub którymi możesz zarządzać, i zgodnie z regulaminami aplikacji.

Licencja: [GPL-3.0](LICENSE). Projekt nie jest powiązany z Apple.
