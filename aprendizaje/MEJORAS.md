# Mejoras de flow-bot

Una mejora pequeña por día como máximo, con su prueba. La anota Claude en la revisión de las 4 AM.

- 2026-12-23: tendencias.py lee la pestaña de videos cuando un canal no tiene pestaña de shorts. El 22-dic, 4 de los 8 mejores canales del género (Studios MDE, Corazones en Corto, Tienda de Peliculas, Novelas AA) se perdían con "This channel does not have a shorts tab". Prueba: tests/test_tendencias.py::test_canal_sin_pestana_de_shorts_usa_videos.
