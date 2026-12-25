# Needs a TeX Live with IEEEtran (Debian/Ubuntu: texlive-publishers texlive-latex-extra texlive-pictures).
main.pdf: main.tex $(wildcard sections/*.tex) ../literature/related-work.tex ../literature/references.bib
	pdflatex -interaction=nonstopmode -halt-on-error main
	BIBINPUTS=../literature: bibtex main
	pdflatex -interaction=nonstopmode -halt-on-error main
	pdflatex -interaction=nonstopmode -halt-on-error main

clean:
	rm -f main.aux main.bbl main.blg main.log main.out main.pdf

.PHONY: clean
