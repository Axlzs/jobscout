docker start jobscout-pg # start temporary database

# on the same line, so pytest actually receives the variable
JOBSCOUT_TEST_DSN=postgresql://postgres:postgres@localhost:5433/jobscout_test python -m pytest

docker stop jobscout-pg # stop temporary database
