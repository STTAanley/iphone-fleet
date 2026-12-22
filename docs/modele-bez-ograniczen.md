# Modele bez ograniczeń na kartę 8 GB

Stan na 22 grudnia 2026. Karta: NVIDIA RTX 4060 Ti 8 GB, pamięć RAM 32 GB. Żaden z tych modeli nie był jeszcze
pobrany ani sprawdzony na telefonie. To wybór na podstawie danych ze stron modeli.

## Wybór

**`huihui_ai/qwen3.5-abliterated:4b`**, 3,3 GB do pobrania.

- Ma usunięte odmowy. Strona Ollamy podaje, że przyjmuje obrazy, ale autor nie opisuje, jak zachował tę część modelu.
  Rozstrzygnie to przycisk „Sprawdź” w panelu. Jeśli test się nie uda, następny w kolejce jest
  `huihui_ai/qwen3-vl-abliterated:4b`: ten sam rozmiar, model od początku do obrazów, ale słabszy w zadaniach.
- W teście obsługi telefonu (AndroidWorld) oryginalny Qwen3.5 w wersji 4B ma 58,6, a dwa razy większa wersja 9B 57,8.
  Większy model nie daje więc nic przy obsłudze ekranu.
- Mieści się w pamięci karty z zapasem. To ważne, bo Windows i otwarte programy zajmowały już ok. 2,7 GB z 8 GB, więc
  wolne było ok. 5,5 GB. Model, który się nie mieści, liczy częściowo procesor i każdy krok trwa dużo dłużej.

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
- Model bez odmów rzadziej ostrzega. W panelu ustaw „Pyta przed każdym krokiem”.

## Uruchomienie

```
ollama pull huihui_ai/qwen3.5-abliterated:4b
```

W panelu: Modele AI, Ollama, wpisz `huihui_ai/qwen3.5-abliterated:4b`, kliknij „Sprawdź”, potem „Zapisz”.

## Źródła

- Rozmiary i obsługa obrazów: [qwen3.5-abliterated](https://ollama.com/huihui_ai/qwen3.5-abliterated/tags),
  [qwen3-vl-abliterated](https://ollama.com/huihui_ai/qwen3-vl-abliterated/tags),
  [gemma-4-abliterated](https://ollama.com/huihui_ai/gemma-4-abliterated/tags)
- Wyniki Qwen3.5: [4B](https://huggingface.co/Qwen/Qwen3.5-4B), [9B](https://huggingface.co/Qwen/Qwen3.5-9B)
- Wyniki Qwen3-VL: [Step-GUI, tabele 3 i 4](https://arxiv.org/html/2512.15431)
