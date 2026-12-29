# Contribuer à Firmin

Merci de votre aide. Les tickets et les propositions sont acceptés en français ou en anglais.

## Signaler un problème

Indiquez votre version de Windows, votre carte graphique, la sortie de `firmin doctor`, et ce que vous attendiez.
Relisez les journaux avant de les coller : ils peuvent contenir vos phrases, des noms de fichiers ou des noms d'applications.

Pour une faille de sécurité, n'ouvrez pas de ticket public : utilisez « Report a vulnerability » dans l'onglet Security.

## Modifier le code

```powershell
py -3.12 -m venv .venv
.venv\Scripts\pip install -e ".[voice,docs,dev]"
.venv\Scripts\python -m pytest -q
```

- Une proposition par sujet, avec un test quand le comportement change.
- Pas de service payant obligatoire : `tests/test_zero_cost.py` le vérifie.
- Toute nouvelle action passe par `ToolRegistry` avec un niveau de risque (voir `docs/SECURITE.md`).
- Pas de données personnelles dans les exemples ni dans les tests.
