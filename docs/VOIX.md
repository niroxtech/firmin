# Voix de Firmin

| Moteur (`[voice.tts] engine`) | Pour qui | À savoir |
|---|---|---|
| `piper` (défaut) | tout le monde | voix française `fr_FR-tom-medium`, rapide sur processeur |
| `pocket` | voix plus naturelle | processeur ; compte Hugging Face gratuit et voix de référence à créer |
| `kokoro` | accent britannique | voix `bm_george`, `bm_lewis`, `bm_daniel`, `bm_fable` lisant le français |
| `qwen` | créer une voix | carte NVIDIA ; trop lent pour converser sur 8 Go |
| `sapi` | secours | voix Windows, rien à télécharger |

## Créer une voix originale

Qwen3-TTS invente une voix à partir d'une description. Aucune voix réelle n'est copiée. Comptez environ 12 Go libres.

```powershell
.venv\Scripts\pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
.venv\Scripts\pip install -e .[qwen]
firmin voice design            # crée et fait écouter trois voix
firmin voice design --pick 1   # garde la première
```

La voix choisie est ensuite lue par Pocket TTS, qui est assez rapide pour converser. Son modèle demande une
inscription gratuite, une seule fois :

1. Créez un compte sur huggingface.co.
2. Acceptez les conditions sur https://huggingface.co/kyutai/pocket-tts.
3. Créez un jeton en lecture sur https://huggingface.co/settings/tokens.
4. Lancez `.venv\Scripts\hf auth login` et collez le jeton.

Si le modèle est inaccessible, Firmin revient à la voix de secours (`fallback`, Piper).

N'utilisez pas la voix d'une personne réelle sans son accord.
