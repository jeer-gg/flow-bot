# Mejoras de flow-bot

Una mejora pequeña por día como máximo, con su prueba. La anota Claude en la revisión de las 4 AM.

- 2026-12-23: tendencias.py lee la pestaña de videos cuando un canal no tiene pestaña de shorts. El 22-dic, 4 de los 8 mejores canales del género (Studios MDE, Corazones en Corto, Tienda de Peliculas, Novelas AA) se perdían con "This channel does not have a shorts tab". Prueba: tests/test_tendencias.py::test_canal_sin_pestana_de_shorts_usa_videos.
- 2026-12-29 (pedido de Jeremi): mundo de PERRITOS ADULTOS de razas pequeñas (config: novelas.mundos.perros). El mismo día pidió que fueran perros normales: cuatro patas, sin ropa (solo collar, pañuelo o lazo) y sin forma humana). Las cuentas 2 y 3 cambian ya; la 1 y la 4 al terminar su episodio. Cada mundo usa su propia biblia, fotos, proyecto de Flow y lecciones del director. Prueba: tests/test_perritos.py.
- 2026-12-30 (pedido de Jeremi): un cachorro por novela (guion.cachorros: Copo, Miga, Estrellita, Lili; parecen recién nacidos y no hablan), solo en capítulos o escenas donde aporte y nunca en el romance. A las novelas ya empezadas se les suma en los capítulos que faltan (biblia._sumar_cachorro). Prueba: tests/test_perritos.py.
