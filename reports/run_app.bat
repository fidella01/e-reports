@echo off
cd /d "%~dp0"
python -m pip install streamlit plotly reportlab --quiet
echo Starting Report Maker... keep this window open while people use it.
python -m streamlit run app.py --theme.base light --theme.primaryColor "#17A34A" --theme.backgroundColor "#FFFFFF" --theme.secondaryBackgroundColor "#F1F5F2" --theme.textColor "#111111"
pause
