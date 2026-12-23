@echo off
rem ================================================================
rem  Company enrichment benchmark - the hand-check website
rem  Double-click: opens the hand-check in your browser (separate from the control panel).
rem  Keep this window open while you work; close it when you're done.
rem ================================================================
call "%~dp0run_benchmark.bat" review %*
if errorlevel 1 pause
