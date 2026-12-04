"""Signal sonore de fin de commande, synthétisé sans dépendance Python externe.

La lecture utilise un lecteur système disponible et reste facultative : une
panne audio ne transforme jamais un traitement réussi en échec.
"""

from __future__ import annotations

import argparse
from array import array
import logging
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import wave

from lib.parameterized_component import ParameterizedComponent

LOGGER = logging.getLogger(__name__)
SAMPLE_RATE = 22050  # Hz, mono PCM signé 16 bits.
DURATION = 2.0  # Secondes ; arpège puis résonance de la dernière note.
PEAK_LEVEL = .9  # Crête rapportée à la pleine échelle 16 bits.
# Carillon ascendant do5–mi5–sol5–do6 : (départ s, fréquence Hz, amortissement 1/s).
CHIME_NOTES = ((0., 523.25, 4.), (.14, 659.26, 4.), (.28, 783.99, 4.), (.42, 1046.5, 2.2))
CHIME_PARTIALS = ((1., .6), (2., .25), (3., .15))  # Rang harmonique, poids.
PLAYBACK_TIMEOUT = 5.0  # Secondes, pour ne pas retenir une commande terminée.


class CompletionSound(ParameterizedComponent):
    """Produit un carillon après succès, indépendamment des moteurs d'image."""

    @classmethod
    def add_arguments(cls, parser: argparse.ArgumentParser) -> None:
        """Expose le signal de succès, mémorisable avec --save-config."""
        parser.add_argument(
            '--completion-sound', action=argparse.BooleanOptionalAction, default=True,
            help='Jouer un carillon à la fin réussie du traitement (activé par défaut)',
        )

    @staticmethod
    def write_dong(path: Path) -> None:
        """Écrit le carillon de fin : WAV mono PCM 16 bits de 2 s à 22 050 Hz.

        Quatre notes de cloche en arpège majeur ascendant (CHIME_NOTES,
        do5, mi5, sol5, do6, espacées de 140 ms) ; chaque note additionne les
        harmoniques CHIME_PARTIALS, plus amorties à mesure que le rang monte,
        avec une attaque de 5 ms. La dernière note s'éteint plus lentement.
        Le signal est normalisé à PEAK_LEVEL de la pleine échelle puis éteint
        sur les 50 dernières millisecondes. Les erreurs d'écriture remontent.
        """
        count = round(SAMPLE_RATE * DURATION)
        values = [0.] * count
        for start, frequency, decay in CHIME_NOTES:
            for index in range(round(start * SAMPLE_RATE), count):
                time = index / SAMPLE_RATE - start
                attack = min(1., time / .005)
                values[index] += attack * sum(
                    weight * math.exp(-decay * rank * time)
                    * math.sin(2 * math.pi * rank * frequency * time)
                    for rank, weight in CHIME_PARTIALS)
        peak = max(abs(value) for value in values) or 1.
        samples = array('h')
        for index, value in enumerate(values):
            release = min(1., (DURATION - index / SAMPLE_RATE) / .05)
            samples.append(round(32767 * PEAK_LEVEL * release * value / peak))
        if sys.byteorder != 'little':
            samples.byteswap()
        with wave.open(str(path), 'wb') as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(SAMPLE_RATE)
            stream.writeframes(samples.tobytes())

    def play(self, args: argparse.Namespace | None = None) -> bool:
        """Joue une fois après succès ; retourne False si désactivé ou indisponible.

        L'appelant décide du succès et appelle ce service au niveau de la
        commande complète, jamais pour chaque sous-traitement. dry_run reste
        silencieux. La lecture Linux/macOS utilise un lecteur système trouvé
        dans PATH, avec un délai de cinq secondes par tentative ; Windows
        utilise winsound. Les fichiers temporaires sont supprimés après lecture.
        Les erreurs audio sont journalisées sans modifier le résultat du calcul.
        """
        args = self._get_args(args)
        if not getattr(args, 'completion_sound', True) or getattr(args, 'dry_run', False):
            return False
        try:
            with tempfile.TemporaryDirectory(prefix='siril-completion-') as directory:
                path = Path(directory) / 'dong.wav'
                self.write_dong(path)
                if sys.platform == 'win32':
                    import winsound

                    try:
                        winsound.PlaySound(str(path), winsound.SND_FILENAME)
                        return True
                    except RuntimeError as error:
                        LOGGER.warning('Signal sonore indisponible : %s', error)
                        return False
                players = ([('afplay', [])] if sys.platform == 'darwin' else [
                    ('paplay', []), ('pw-play', []), ('aplay', ['-q']),
                ])
                players.append(('ffplay', ['-nodisp', '-autoexit', '-loglevel', 'error']))
                for name, options in players:
                    player = shutil.which(name)
                    if player is None:
                        continue
                    try:
                        result = subprocess.run(
                            [player, *options, str(path)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=PLAYBACK_TIMEOUT, check=False,
                        )
                        if result.returncode == 0:
                            return True
                    except (OSError, subprocess.TimeoutExpired):
                        continue
            LOGGER.warning('Signal sonore indisponible : aucun lecteur audio utilisable')
        except OSError as error:
            LOGGER.warning('Signal sonore indisponible : %s', error)
        return False
