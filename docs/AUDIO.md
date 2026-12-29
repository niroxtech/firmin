# Micro, enceinte et écho

## Choisir les périphériques

```powershell
firmin voice devices                          # liste les micros et les sorties
firmin voice mic-test                         # la barre doit monter quand vous parlez
firmin voice say "Bonsoir" --output Realtek   # essaie une sortie (morceau du nom ou numéro)
firmin voice say "Bonsoir" --output Realtek --save
```

Sans réglage, Firmin prend le micro et la sortie par défaut de Windows. Pour les imposer, dans `config.toml` :

```toml
[voice]
input_device = "USB"                # morceau du nom, ou numéro
output_device = "Enceinte,Realtek"  # essayés dans l'ordre
mic_gain = 2.0                      # si vous parlez de loin
```

## Annulation d'écho

La voix de Firmin sort de l'enceinte et revient dans le micro. Il la retire du signal pour ne pas s'entendre lui-même.
Avec une enceinte Bluetooth, mesurez le retard une fois, en silence :

```powershell
firmin voice calibrate
```

Placez l'enceinte derrière ou à côté du micro, à volume modéré. Si le début des réponses est coupé, augmentez
`output_preroll_ms` (400 à 500).

## Mieux reconnaître votre voix (facultatif)

- `firmin voice wake-enroll` : dix « Firmin » dits sur des tons différents, pour un réveil plus fiable.
- `firmin voice enroll` : empreinte de votre voix, pour que vous seul puissiez l'interrompre. Demande `pip install -e .[speaker]`.

Ces empreintes restent dans `%LOCALAPPDATA%\Firmin\voices`. Ne les partagez pas : ce sont des données biométriques.
