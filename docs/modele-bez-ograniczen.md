# Modele bez ograniczeń na kartę 8 GB

Stan na 23 grudnia 2026. Karta: NVIDIA RTX 4060 Ti 8 GB, pamięć RAM 32 GB.

## Wybór

**`huihui_ai/qwen3.5-abliterated:4b`**, 3,3 GB. Włączasz go jednym kliknięciem w *Ustawienia > Modele AI*.

**Nie zostawiaj mu telefonów bez nadzoru.** Osiem tych samych zadań na prawdziwym iPhonie 11:

| Zadanie | Qwen3.5 4B bez odmów | Claude Sonnet (plan) |
| --- | --- | --- |
| Wersja iOS | dobrze, 24 s | dobrze, 9 s |
| Ocena aplikacji Wolt w App Store | nie skończył w 60 s | dobrze, 23 s |
| Adres Muzeum Narodowego w Krakowie z Map | nie skończył w 60 s | dobrze, 15 s |
| O czym jest strona example.com | dobrze, 39 s | dobrze, 8 s |
| Poziom baterii | nie skończył w 60 s | dobrze, 8 s |
| Godzina w pierwszym mieście w Zegarze | dobrze, 27 s | dobrze, 7 s |
| Jutrzejsza pogoda w Warszawie | dobrze, 22 s | dobrze, 14 s |
| Numer telefonu restauracji z Google | **zmyślił „123 456 789”** | dobrze, 8 s |
| **Razem** | **4 z 8** | **8 z 8** |

We wcześniejszych próbach mały model radził sobie też z Woltem, adresem z Map i baterią, więc jego wynik zmienia się z próby
na próbę. Sam namysł trwa na wolnej karcie 1,5 do 2 s na krok. W tym pomiarze część karty zajmował inny program. Program
oznacza w odpowiedziach liczby, których nie było na żadnym ekranie.

Większy `huihui_ai/qwen3.5-abliterated:9b` (6,6 GB) mieści się na karcie tylko, gdy nic innego jej nie używa, i potrzebuje ok. 8 s na krok. W
limicie 75 s skończył 3 z 8 zadań. Na 8 GB się nie opłaca. Do samodzielnej pracy otwartego modelu potrzebna jest karta z
większą pamięcią, np. 24 GB, i większy model. Tego jeszcze nie sprawdzono.

**Karta musi być wolna.** Gdy ComfyUI liczył obrazy na tej samej karcie, jeden krok trwał od 3 do ponad 60 s, a Ollama raz przerwała pracę z
braku pamięci.

## Porównanie

ScreenSpot Pro sprawdza trafianie w elementy ekranu, AndroidWorld całe zadania na telefonie. Więcej znaczy lepiej.
Wyniki dotyczą oryginalnych modeli. Wersje bez odmów mogą być trochę gorsze i nikt nie podał dla nich takich testów.

| Model bez ograniczeń | Pobieranie | Trafianie | Zadania | Na 8 GB |
| --- | --- | --- | --- | --- |
| **Qwen3.5 4B** | 3,3 GB | 60,3 | **58,6** | mieści się z zapasem |
| Qwen3.5 4B, dokładniejszy zapis (`4b-q8_0`) | 5,2 GB | 60,3 | 58,6 | na styk, po zamknięciu innych programów |
| Qwen3.5 9B | 6,6 GB | **65,2** | 57,8 | nie mieści się przy otwartym Windowsie |
| Qwen3-VL 4B | 3,3 GB | 59,5 | 45,3 | mieści się, ale słabszy w zadaniach |
| Qwen3-VL 8B | 6,1 GB | 54,6 | 47,6 | na styk, a słabszy od 4B powyżej |
| Gemma 4 E4B | 6,3 GB | brak danych | brak danych | na styk |
| Qwen3.6, Qwen4 | od 17 GB | | | za duże |

Dla wyników Qwen3-VL źródłem jest inna praca niż dla Qwen3.5, więc te dwie grupy porównuj ostrożnie.

## Czego się spodziewać

- Model lokalny obsłuży telefony po kolei, a nie dwadzieścia naraz. Przy wielu telefonach szybszy będzie model w chmurze.
- Najlepsze małe modele kończą w tym teście niecałe 60% zadań. Zadania muszą być krótkie i konkretne.
- Model potrafi z przekonaniem podać zły wynik, tak jak w Kalkulatorze. Ważne rzeczy sprawdzaj na zrzucie.
- Model bez odmów rzadziej ostrzega. W panelu ustaw „Pyta o każdy krok”.

## Uruchomienie

W panelu: *Ustawienia > Modele AI > Włącz jednym kliknięciem*. Ręcznie: `ollama pull huihui_ai/qwen3.5-abliterated:4b`, a potem
w panelu wybierz Ollamę i wpisz tę nazwę.

## Źródła

- Rozmiary i obsługa obrazów: [qwen3.5-abliterated](https://ollama.com/huihui_ai/qwen3.5-abliterated/tags),
  [qwen3-vl-abliterated](https://ollama.com/huihui_ai/qwen3-vl-abliterated/tags),
  [gemma-4-abliterated](https://ollama.com/huihui_ai/gemma-4-abliterated/tags)
- Wyniki Qwen3.5: [4B](https://huggingface.co/Qwen/Qwen3.5-4B), [9B](https://huggingface.co/Qwen/Qwen3.5-9B)
- Wyniki Qwen3-VL: [Step-GUI, tabele 3 i 4](https://arxiv.org/html/2512.15431)
