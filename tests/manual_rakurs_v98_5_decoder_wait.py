"""Isolated scheduling fixture: no database access and no hardware I/O."""
from unittest.mock import patch
from standalone import decoder_worker as worker

def main():
    for read,idle,expected in (
        (0,1,(1,2)),(0,2,(2,4)),(0,4,(4,5)),(0,5,(5,5)),
        (1,5,(1,1)),(63,4,(1,1)),(64,5,(0,1)),
    ):
        assert worker.next_wait(read,idle)==expected
    for read,idle in ((-1,1),(65,1),(1,3),(True,1)):
        try:worker.next_wait(read,idle)
        except ValueError:pass
        else:raise AssertionError("invalid scheduling input accepted")
    sequence=[(0,0),(0,0),(0,0),(0,0),(0,0),(1,0),(0,0),(64,100),(2,0),(0,0)]
    class StopLoop(Exception):pass
    sleeps=[]
    with patch.dict(worker.os.environ,{"RAKURS_DECODER_APPROVED":"YES"}), \
         patch("sys.argv",["decoder","--run"]), \
         patch.object(worker,"run_batch",side_effect=sequence+[StopLoop()]) as run, \
         patch.object(worker.time,"sleep",side_effect=sleeps.append):
        try:worker.main()
        except StopLoop:pass
        assert run.call_count==len(sequence)+1
        assert sleeps==[1,2,4,5,5,1,1,1,1],sleeps
    with patch.dict(worker.os.environ,{"RAKURS_DECODER_APPROVED":"YES"}), \
         patch("sys.argv",["decoder","--once"]), \
         patch.object(worker,"run_batch",return_value=(1,2)) as run, \
         patch.object(worker.time,"sleep") as sleep:
        worker.main()
        run.assert_called_once()
        sleep.assert_not_called()
    with patch("sys.argv",["decoder"]),patch.object(worker,"run_batch") as run:
        worker.main()
        run.assert_not_called()
    print("ADAPTIVE_DECODER_WAIT_FIXTURE=PASS",flush=True)

if __name__=="__main__":main()
