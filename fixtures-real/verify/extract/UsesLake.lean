import Lake.Util.Casing
import ImportGraphLake.CurrentModule

def platformName : String := Lake.toUpperCamelCaseString "dev_platform"
def currentModule : IO Lean.Name := ImportGraph.getCurrentModule
