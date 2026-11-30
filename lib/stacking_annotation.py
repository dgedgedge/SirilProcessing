"""Comptes et caractéristiques des poses/panneaux associés à l'image scientifique.

Les comptes décrivent les sources indépendantes proposées au moteur de stacking,
jamais les entrées répétées par pondération. Voir postProcess/annotations.md.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from pathlib import Path

from astropy.io import fits

from lib.output_layout import OutputLayout
from lib.type_defs import JSONReport

MAX_REPORT_BYTES = 32 * 1024 * 1024  # Éviter les volumineux audits de restauration.


class StackingAnnotation:
    """Résout les rapports explicites d'un stack ou d'une mosaïque, sans les modifier."""

    @staticmethod
    def summarize_headers(headers: Iterable[fits.Header]) -> JSONReport:
        """Résume les valeurs finies des poses retenues, sans moyenne ni pondération.

        CCD-TEMP est en degrés Celsius. Gain et offset gardent les unités des
        en-têtes. Chaque champ porte minimum, maximum et nombre de poses
        renseignées ; les booléens et données non numériques sont ignorés.
        """
        rows = list(headers)
        summary: JSONReport = {'total': len(rows)}
        for key in ('CCD-TEMP', 'GAIN', 'OFFSET'):
            values = []
            for header in rows:
                item = header.get(key)
                if isinstance(item, bool) or item is None:
                    continue
                try:
                    value = float(item)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(value):
                    values.append(value)
            if values:
                summary[key] = dict(min=min(values), max=max(values), count=len(values))
        return summary

    @classmethod
    def capture_acquisition(
        cls, sources: Iterable[Path], latest_ns: int | None = None,
    ) -> JSONReport:
        """Capture les poses distinctes ; absences et fichiers trop récents restent inconnus.

        ``latest_ns`` est la date limite de modification, en nanosecondes Unix,
        pour relire les poses d'un rapport historique sans reprendre une
        calibration postérieure à son empilement.
        """
        paths = list(dict.fromkeys(Path(path).resolve() for path in sources))
        headers = []
        for path in paths:
            try:
                if latest_ns is not None and path.stat().st_mtime_ns > latest_ns:
                    headers.append(fits.Header())
                    continue
                headers.append(fits.getheader(path))
            except (OSError, ValueError):
                headers.append(fits.Header())
        return cls.summarize_headers(headers)

    @staticmethod
    def acquisition_text(stack: JSONReport) -> str:
        """Formate les plages et les valeurs constantes sur la ligne de comptage.

        Un relevé historique limité au FITS de référence est explicitement
        identifié. Une mesure partielle indique le nombre de poses renseignées.
        Les champs absents ou invalides ne deviennent jamais zéro.
        """
        summary = stack.get('acquisition')
        if not isinstance(summary, dict):
            return ''
        total = summary.get('total')
        if type(total) is not int or total <= 0:
            return ''
        parts = []
        for key, label, unit in (
            ('CCD-TEMP', 'Température', ' °C'), ('GAIN', 'Gain', ''), ('OFFSET', 'Offset', ''),
        ):
            item = summary.get(key)
            if not isinstance(item, dict):
                continue
            low, high, count = item.get('min'), item.get('max'), item.get('count')
            if (any(isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) for value in (low, high))
                    or low > high or type(count) is not int or not 0 < count <= total):
                continue
            value = f'{low:g}' if low == high else f'{low:g} à {high:g}'
            if stack.get('acquisition_reference'):
                label += ' (référence)'
            part = f'{label} : {value}{unit}'
            if count < total:
                part += f' ({count}/{total} poses renseignées)'
            parts.append(part)
        return ' | '.join(parts)

    @classmethod
    def _count_line(cls, stack: JSONReport) -> str:
        """Distingue un véritable empilement de la transmission d'une pose unique."""
        label = ('Image unique, sans empilement (retenue/total)'
                 if stack.get('stacking_skipped') else 'Images empilées (retenues/total)')
        line = f"{label} : {stack['retained']}/{stack['total']}"
        settings = cls.acquisition_text(stack)
        return line + (' | ' + settings if settings else '')

    @staticmethod
    def _astrometry_lines(stack: JSONReport, prefix: str = '') -> list[str]:
        """Signale un échec initial explicite, indépendamment du WCS final.

        Le statut vient de ``initial_astrometry.status`` du rapport de stack
        validé. Un ancien rapport, une étape désactivée ou un statut inconnu
        ne constituent pas un échec. ``prefix`` identifie le panneau d'une
        mosaïque ; aucun échec n'est alors attribué aux autres panneaux.
        """
        initial = stack.get('initial_astrometry')
        if not isinstance(initial, dict) or initial.get('status') != 'failed':
            return []
        line = prefix + 'Résolution astrométrique initiale : échec'
        if initial.get('fallback') == 'star_registration':
            line += ' — alignement par étoiles'
        return [line]

    @staticmethod
    def _read(path: Path, source: Path, output_key: str) -> JSONReport:
        """Refuse un rapport étranger ou antérieur à son image source existante."""
        if path.stat().st_size > MAX_REPORT_BYTES:
            raise ValueError(f'Rapport de provenance trop volumineux : {path}')
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or not isinstance(data.get(output_key), str):
            raise ValueError(f'Rapport de provenance invalide : {path}')
        output = Path(data[output_key])
        output = (output if output.is_absolute() else path.parent / output).resolve()
        if output != source.resolve():
            raise ValueError(f'Rapport associé à une autre image : {path}')
        if source.exists() and source.stat().st_mtime_ns > path.stat().st_mtime_ns:
            raise ValueError(f'Image modifiée après le rapport de stacking : {source}')
        return data

    @classmethod
    def _stack(cls, source: Path, latest_ns: int | None = None) -> JSONReport:
        """Lit comptes, réglages d'acquisition et statut initial d'un stack terminé.

        Le statut facultatif est exposé uniquement après validation de la
        provenance, de la date et des comptes ; aucun état du WCS final
        n'est utilisé pour reconstituer l'issue de l'astrométrie initiale.
        Les instantanés d'acquisition priment sur la relecture des sources
        historiques ; un repli limité au FITS de référence est identifié.
        """
        report = source.with_suffix('.drizzle.json')
        result: JSONReport = {'source': str(source), 'report_path': str(report),
                              'retained': None, 'total': None, 'status': 'UNAVAILABLE'}
        if not report.is_file():
            return result
        try:
            if latest_ns is not None and report.stat().st_mtime_ns > latest_ns:
                raise ValueError('Le rapport du panneau est postérieur à la mosaïque')
            data = cls._read(report, source, 'output')
            if data.get('status') != 'completed':
                raise ValueError('Le rapport ne décrit pas un empilement terminé')
            total = data.get('metadata', {}).get('unique_inputs')
            retained = data.get('final_selection', {}).get('independent_retained')
            if (type(total) is not int or type(retained) is not int
                    or not 0 < retained <= total):
                raise ValueError('Comptes de poses indépendantes invalides ou absents')
            result.update(status='AVAILABLE', retained=retained, total=total)
            result['stacking_skipped'] = data.get('stacking_skipped') is True
            acquisition = data.get('acquisition')
            if isinstance(acquisition, dict):
                result['acquisition'] = acquisition
            else:
                sources = data.get('final_selection', {}).get('sources')
                if (isinstance(sources, list) and len(sources) == retained
                        and all(isinstance(value, str) for value in sources)):
                    paths = [(Path(value) if Path(value).is_absolute() else report.parent / value)
                             for value in sources]
                    result['acquisition'] = cls.capture_acquisition(paths, report.stat().st_mtime_ns)
                else:
                    result['acquisition'] = cls.capture_acquisition([source])
                    result['acquisition_reference'] = True
            initial = data.get('initial_astrometry')
            if isinstance(initial, dict):
                result['initial_astrometry'] = {
                    key: initial[key] for key in ('status', 'fallback') if key in initial
                }
        except (OSError, ValueError, TypeError, AttributeError) as error:
            result.update(status='INVALID', reason=str(error))
        return result

    @classmethod
    def describe(cls, source: Path) -> JSONReport:
        """Prépare les lignes d'encart depuis l'image d'origine du post-traitement.

        Parameters
        ----------
        source : Path
            Stack ou mosaïque scientifique, avant restauration/rendu. Les seuls
            rapports consultés sont ses voisins .drizzle.json ou .json et les
            rapports des panneaux explicitement référencés par la mosaïque.

        Returns
        -------
        JSONReport
            Lignes françaises, statut et provenance des comptes et des échecs
            astrométriques initiaux explicitement enregistrés. Un panneau
            sans compte fiable reste « inconnu », jamais zéro. Les absences et
            incohérences de métadonnées n'empêchent pas l'annotation du ciel.
        """
        source = source.resolve()
        stack = cls._stack(source)
        if stack['status'] == 'AVAILABLE':
            return {'status': 'AVAILABLE', 'kind': 'stack', 'panels': [stack],
                    'lines': [cls._count_line(stack)] + cls._astrometry_lines(stack)}
        layout = OutputLayout.for_source(source)
        report = layout.mosaic / 'mosaic.json' if layout else source.with_suffix('.json')
        result: JSONReport = {'status': stack['status'], 'kind': 'unknown',
                              'lines': [], 'panels': [], 'source': str(source)}
        if not report.is_file():
            if stack.get('reason'):
                result['reason'] = stack['reason']
            return result
        try:
            data = cls._read(report, source, 'output_image')
            if data.get('assembled') is False:
                original = data.get('image_path')
                if not isinstance(original, str):
                    raise ValueError('Référence du stack calibré absente du relais')
                path = Path(original)
                path = (path if path.is_absolute() else report.parent / path).resolve()
                if path == source:
                    raise ValueError('Relais de stacking cyclique')
                count = cls._stack(path)
                lines = ([cls._count_line(count)]
                         if count['status'] == 'AVAILABLE' else [])
                lines.extend(cls._astrometry_lines(count))
                return dict(status=count['status'], kind='stack', panels=[count], lines=lines,
                            relay_source=str(source), relay_report=str(report))
            paths = data.get('input_files')
            if (not isinstance(paths, list) or len(paths) < 2
                    or not all(isinstance(p, str) and p for p in paths)):
                raise ValueError('Liste des panneaux absente ou invalide')
            panels = [(Path(p) if Path(p).is_absolute() else report.parent / p).resolve()
                      for p in paths]
            if len(set(panels)) != len(panels) or source in panels:
                raise ValueError('Panneaux de mosaïque répétés ou cycliques')
            counts = [cls._stack(p, report.stat().st_mtime_ns) for p in panels]
            lines = [f'Mosaïque : {len(panels)} panneaux',
                     'Images empilées par panneau (retenues/total) :']
            for index, (panel, count) in enumerate(zip(panels, counts), 1):
                ratio = (f"{count['retained']}/{count['total']}"
                         if count['status'] == 'AVAILABLE' else 'inconnu')
                if count.get('stacking_skipped'):
                    ratio += ' (pose unique, sans empilement)'
                settings = cls.acquisition_text(count)
                if settings:
                    ratio += ' | ' + settings
                lines.append(f'P{index} · {panel.parent.name} : {ratio}')
            for index, count in enumerate(counts, 1):
                lines.extend(cls._astrometry_lines(count, f'P{index} · '))
            result.update(
                status='AVAILABLE' if all(c['status'] == 'AVAILABLE' for c in counts)
                else 'PARTIAL', kind='mosaic', panel_count=len(panels),
                report_path=str(report), panels=counts, lines=lines,
            )
        except (OSError, ValueError, TypeError, AttributeError) as error:
            result.update(status='INVALID', reason=str(error))
        return result
