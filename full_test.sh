docker start jobscout-pg # start temporary database

JOBSCOUT_TEST_DSN=postgresql://postgres:postgres@localhost:5433/jobscout_test
python -m pytest

docker stop jobscout-pg # stop temporary database
