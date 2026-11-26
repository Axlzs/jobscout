echo "Converting jobs.sqlite to listings.csv"
sqlite3 -header -csv jobs.sqlite "SELECT * FROM v_inbox;" >listings.csv

echo "Done!"
